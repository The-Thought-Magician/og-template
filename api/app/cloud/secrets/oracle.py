"""Oracle Cloud Vault secrets calls: the management API `/20180608` and retrieval `/20190301`.

A secret is a row of the secrets table, and its OCID is made from the row number, so a secret made
through another cloud's calls is never found here. Each version is a row too, and its value is
sealed with the secret and version numbers, so a copied row does not open. Every change locks the
secret's row first, and `if-match` is the etag the secret had at its last change.
"""

import hashlib
import json
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qsl, unquote

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth, secret_store
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.secrets import oracle_shape as shape
from app.models import CloudSecret, CloudSecretVersion

PREFIXES = ("/20180608/", "/20190301/")
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.")
ROTATION = (
    "Rotation needs a function or an Autonomous Database as its target, "
    "and this server has neither."
)
UNBUILT = {
    "rotationConfig": ROTATION,
    "replicationConfig": "Replicas in other regions are not built yet.",
}
Handler = Callable[..., Awaitable[Response]]


def matches(raw_path: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith(PREFIXES)


async def answer(call: Call) -> Response:
    caller = await auth.oracle_caller(call)
    api, *parts = [unquote(part) for part in call.request.raw_path.split("/")[1:]]
    handler, args = _route(call.request.method, api, parts)
    return await handler(call, caller, *args)


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )


def _route(method: str, api: str, parts: list[str]) -> tuple[Handler, tuple[str, ...]]:
    """The operation a path and method name. `*` in a pattern takes any one segment."""
    table = MANAGEMENT if api == "20180608" else RETRIEVAL
    for pattern, handlers in table:
        if len(pattern) != len(parts) or any(
            p not in ("*", s) for p, s in zip(pattern, parts, strict=True)
        ):
            continue
        handler = handlers.get(method)
        if handler is None:
            raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)
        return handler, tuple(s for p, s in zip(pattern, parts, strict=True) if p == "*")
    raise Refused("NotFound", "There is no operation at that path and method.", 404)


def _json(
    call: Call, body: object, *, etag: str | None = None, next_page: str | None = None
) -> Response:
    headers = {"opc-request-id": call.request.request_id}
    if etag is not None:
        headers["etag"] = etag
    if next_page is not None:
        headers["opc-next-page"] = next_page
    return Response(json.dumps(body), 200, headers=headers, media_type="application/json")


def _done(call: Call, row: CloudSecret) -> Response:
    return Response(
        status_code=200,
        headers={"opc-request-id": call.request.request_id, "etag": _etag(row)},
    )


def _etag(row: CloudSecret) -> str:
    """Changes with each change to the secret, so an `if-match` from an older read is refused."""
    stamp = row.updated_at.astimezone(UTC).isoformat()
    return hashlib.sha256(f"{row.id}:{stamp}".encode()).hexdigest()


def _secret_reply(call: Call, row: CloudSecret) -> Response:
    return _json(call, shape.secret_json(row), etag=_etag(row))


def _body(call: Call) -> dict[str, Any]:
    return shape.body_of(call.request.body)


def _query(call: Call) -> dict[str, str]:
    return dict(parse_qsl(call.request.query, keep_blank_values=True))


def _token(call: Call) -> str | None:
    token = call.request.headers.get("opc-retry-token")
    if token is not None and len(token) > 64:
        raise shape.invalid("opc-retry-token is longer than 64 characters.")
    return token or None


def _not_allowed() -> Refused:
    return Refused("NotAuthorized", "This key may not use that secret.", 403)


def _refuse_unbuilt(body: dict[str, Any]) -> None:
    for key, message in UNBUILT.items():
        if body.get(key) is not None:
            raise Refused("MethodNotImplemented", message, 501)


def _check_etag(call: Call, row: CloudSecret) -> None:
    given = call.request.headers.get("if-match")
    if given is not None and given != _etag(row):
        raise Refused("NoEtagMatch", "The if-match value is not the secret's etag.", 412)


def _open(row: CloudSecret) -> None:
    if row.deleted_at is not None:
        raise Refused("Conflict", "The secret is pending deletion, so it cannot change.", 409)


def _touch(call: Call, row: CloudSecret) -> None:
    row.updated_at = call.now


async def _load(call: Call, caller: Caller, ocid: str, *, lock: bool = False) -> CloudSecret:
    """The secret an OCID names, if it is still there and the key may use it."""
    stmt = select(CloudSecret).where(
        CloudSecret.cloud == "oracle", CloudSecret.id == shape.row_number(ocid)
    )
    if lock:
        stmt = stmt.with_for_update()
    row = await call.session.scalar(stmt)
    if row is None or secret_store.removed(row, call.now):
        raise shape.MISSING
    if not caller.may_use_secret(row.name):
        raise _not_allowed()
    return row


async def _versions(session: AsyncSession, secret_id: int) -> list[CloudSecretVersion]:
    rows = await session.scalars(
        select(CloudSecretVersion)
        .where(CloudSecretVersion.secret_id == secret_id)
        .order_by(CloudSecretVersion.number)
    )
    return list(rows)


async def _version(call: Call, row: CloudSecret, raw: str) -> CloudSecretVersion:
    number = shape.int_value(raw, "versionNumber")
    for version in await _versions(call.session, row.id):
        if version.number == number:
            return version
    raise Refused("NotAuthorizedOrNotFound", "The secret version does not exist.", 404)


def _paged[T](
    call: Call, query: dict[str, str], operation: str, items: list[T]
) -> tuple[list[T], str | None]:
    """One page of a list. The next token is sealed for this list and its filters only."""
    limit = shape.limit_of(query)
    filters = sorted((key, value) for key, value in query.items() if key not in ("page", "limit"))
    filter_digest = secret_store.digest(operation, filters)
    start = _start(call, query, filter_digest)
    end = start + limit
    next_token = None
    if end < len(items):
        server = auth.server_secret(call.settings)
        next_token = secret_store.seal_page(server, "oracle", filter_digest, {"o": end})
    return items[start:end], next_token


def _start(call: Call, query: dict[str, str], filter_digest: str) -> int:
    token = query.get("page")
    if token is None:
        return 0
    try:
        position = secret_store.open_page(
            auth.server_secret(call.settings), token, "oracle", filter_digest
        )
    except secret_store.PageError:
        raise shape.invalid("The page token is not valid.") from None
    start = position.get("o")
    if not isinstance(start, int) or start < 0:
        raise shape.invalid("The page token is not valid.")
    return start


def _ordered_versions(
    query: dict[str, str], versions: list[CloudSecretVersion]
) -> list[CloudSecretVersion]:
    shape.choice(query.get("sortBy"), ("VERSION_NUMBER",), "sortBy")
    order = shape.choice(query.get("sortOrder"), ("ASC", "DESC"), "sortOrder") or "DESC"
    return sorted(versions, key=lambda v: v.number, reverse=order == "DESC")


async def _new_version(call: Call, row: CloudSecret, content: shape.Content) -> None:
    """Adds a version and moves the stage: CURRENT, or PENDING if the caller asked for it."""
    versions = await _versions(call.session, row.id)
    settings = dict(row.settings)
    number = settings["last"] + 1
    name = content.name or str(number)
    if any(v.name == name for v in versions):
        raise Refused("Conflict", "A version with this name already exists.", 409)
    server = auth.server_secret(call.settings)
    mark = shape.reuse_mark(server, content.plain)
    rules = settings["rules"]
    if rules["reuse"] and any(
        v.labels.get("digest") == mark and (rules["reuseDeleted"] or shape.readable(v, call.now))
        for v in versions
    ):
        raise Refused("Conflict", "This value was used by an earlier version.", 409)
    is_pending = content.stage == "PENDING"
    stages = ["PENDING"] if is_pending else ["CURRENT"]
    for old in versions:
        moved = _moved_stages(old.labels["stages"], is_pending)
        if moved != old.labels["stages"]:
            old.labels = {**old.labels, "stages": moved}
    expires = None
    if rules["versionDays"] is not None:
        expires = shape.timestamp(call.now + timedelta(days=rules["versionDays"]))
    version = CloudSecretVersion(
        secret_id=row.id,
        name=name,
        number=number,
        state="ACTIVE",
        labels={"stages": stages, "digest": mark},
        settings={"expiresAt": expires, "generated": content.generated},
        created_at=call.now,
    )
    call.session.add(version)
    await call.session.flush()
    version.value = secret_store.seal(server, content.plain, row.id, version.id)
    if not is_pending:
        settings["current"] = number
    settings["last"] = number
    row.settings = settings


def _moved_stages(stages: list[str], is_pending: bool) -> list[str]:
    """CURRENT becomes PREVIOUS, and only one version keeps PREVIOUS. PENDING is one version."""
    if is_pending:
        return [stage for stage in stages if stage != "PENDING"]
    kept = [stage for stage in stages if stage != "PREVIOUS"]
    return ["PREVIOUS" if stage == "CURRENT" else stage for stage in kept]


def _new_settings(
    body: dict[str, Any],
    compartment: str,
    key_id: str,
    rules: dict[str, Any],
    generation: dict[str, Any] | None,
    autogen: bool,
    token: str | None,
    now: datetime,
) -> dict[str, Any]:
    return {
        "compartmentId": compartment,
        "keyId": key_id,
        "description": shape.text(body, "description", shape.TEXT_MAX),
        "freeformTags": shape.mapping(body, "freeformTags"),
        "definedTags": shape.mapping(body, "definedTags"),
        "metadata": shape.mapping(body, "metadata"),
        "rules": rules,
        "generation": generation,
        "autoGenerate": autogen,
        "current": None,
        "last": 0,
        "retry": shape.retry_record("create", token, now),
    }


def _content(details: object, generation: dict[str, Any] | None, autogen: bool) -> shape.Content:
    if details is not None:
        return shape.parse_content(details)
    if autogen and generation is not None:
        return shape.generated(generation)
    raise shape.invalid(
        "Give secretContent, or a secretGenerationContext with enableAutoGeneration set to true."
    )


async def _row_by_name(call: Call, caller: Caller, vault: str, name: str) -> CloudSecret:
    row = await call.session.scalar(
        select(CloudSecret).where(
            CloudSecret.cloud == "oracle", CloudSecret.scope == vault, CloudSecret.name == name
        )
    )
    if row is None or secret_store.removed(row, call.now):
        raise shape.MISSING
    if not caller.may_use_secret(row.name):
        raise _not_allowed()
    return row


async def create_secret(call: Call, caller: Caller) -> Response:
    body = _body(call)
    compartment = shape.required_text(body, "compartmentId", shape.ID_MAX)
    key_id = shape.required_text(body, "keyId", shape.ID_MAX)
    vault = shape.required_text(body, "vaultId", shape.ID_MAX)
    name = shape.required_text(body, "secretName")
    _refuse_unbuilt(body)
    if not caller.may_use_secret(name):
        raise _not_allowed()
    token = _token(call)
    existing = await secret_store.lock(call.session, "oracle", vault, name)
    if existing is not None and secret_store.removed(existing, call.now):
        await call.session.delete(existing)
        await call.session.flush()
        existing = None
    if existing is not None:
        if shape.replayed(existing.settings.get("retry"), "create", token, call.now):
            return _secret_reply(call, existing)
        raise Refused(
            "NotAuthorizedOrResourceAlreadyExists",
            "A secret with this name already exists in this vault.",
            409,
        )
    rules, absolute = shape.rules(body.get("secretRules"), call.now)
    generation = shape.generation(body.get("secretGenerationContext"))
    autogen = shape.flag(body, "enableAutoGeneration")
    content = _content(body.get("secretContent"), generation, autogen)
    row = CloudSecret(
        cloud="oracle",
        scope=vault,
        name=name,
        expires_at=absolute,
        created_at=call.now,
        updated_at=call.now,
        settings=_new_settings(
            body, compartment, key_id, rules, generation, autogen, token, call.now
        ),
    )
    call.session.add(row)
    await call.session.flush()
    await _new_version(call, row, content)
    return _secret_reply(call, row)


async def list_secrets(call: Call, caller: Caller) -> Response:
    query = _query(call)
    compartment = query.get("compartmentId")
    if not compartment:
        raise Refused("MissingParameter", "compartmentId is required.", 400)
    by_name = shape.choice(query.get("sortBy"), ("TIMECREATED", "NAME"), "sortBy") == "NAME"
    order = shape.choice(query.get("sortOrder"), ("ASC", "DESC"), "sortOrder")
    order = order or ("ASC" if by_name else "DESC")
    state = shape.choice(query.get("lifecycleState"), shape.LIFECYCLE, "lifecycleState")
    rows = await _secret_rows(call, caller, query, compartment)
    rows = [row for row in rows if state is None or shape.lifecycle(row) == state]
    rows.sort(key=_sort_key(by_name), reverse=order == "DESC")
    chunk, next_token = _paged(call, query, "secrets", rows)
    return _json(call, [shape.summary_json(row) for row in chunk], next_page=next_token)


def _sort_key(by_name: bool) -> Callable[[CloudSecret], tuple[Any, int]]:
    def key(row: CloudSecret) -> tuple[Any, int]:
        return (row.name if by_name else row.created_at, row.id)

    return key


async def _secret_rows(
    call: Call, caller: Caller, query: dict[str, str], compartment: str
) -> list[CloudSecret]:
    if caller.secret_prefix is None:
        return []
    stmt = select(CloudSecret).where(
        CloudSecret.cloud == "oracle",
        CloudSecret.settings["compartmentId"].astext == compartment,
        or_(CloudSecret.purge_at.is_(None), CloudSecret.purge_at > call.now),
    )
    if caller.secret_prefix:
        stmt = stmt.where(CloudSecret.name.startswith(caller.secret_prefix, autoescape=True))
    if "name" in query:
        stmt = stmt.where(CloudSecret.name == query["name"])
    if "vaultId" in query:
        stmt = stmt.where(CloudSecret.scope == query["vaultId"])
    return list(await call.session.scalars(stmt))


async def get_secret(call: Call, caller: Caller, ocid: str) -> Response:
    return _secret_reply(call, await _load(call, caller, ocid))


async def update_secret(call: Call, caller: Caller, ocid: str) -> Response:
    row = await _load(call, caller, ocid, lock=True)
    _check_etag(call, row)
    _open(row)
    body = _body(call)
    _refuse_unbuilt(body)
    if "currentVersionNumber" in body and body["currentVersionNumber"] != row.settings["current"]:
        raise Refused("Conflict", "The current version is not the one named.", 409)
    settings = dict(row.settings)
    if "description" in body:
        settings["description"] = shape.text(body, "description", shape.TEXT_MAX)
    for key in ("freeformTags", "definedTags", "metadata"):
        if key in body:
            settings[key] = shape.mapping(body, key)
    if "secretRules" in body:
        settings["rules"], row.expires_at = shape.rules(body["secretRules"], call.now)
    if "secretGenerationContext" in body:
        settings["generation"] = shape.generation(body["secretGenerationContext"])
    if "enableAutoGeneration" in body:
        settings["autoGenerate"] = shape.flag(body, "enableAutoGeneration")
    generation = settings["generation"]
    if settings["autoGenerate"] and generation is None:
        raise shape.invalid("enableAutoGeneration needs a secretGenerationContext.")
    row.settings = settings
    content = None
    if "secretContent" in body:
        content = shape.parse_content(body["secretContent"])
    elif "enableAutoGeneration" in body and settings["autoGenerate"] and generation is not None:
        content = shape.generated(generation)
    if content is not None:
        await _new_version(call, row, content)
    _touch(call, row)
    return _secret_reply(call, row)


async def schedule_deletion(call: Call, caller: Caller, ocid: str) -> Response:
    row = await _load(call, caller, ocid, lock=True)
    _check_etag(call, row)
    if row.deleted_at is not None:
        raise Refused("Conflict", "The secret is already pending deletion.", 409)
    row.purge_at = shape.deletion_time(_body(call).get("timeOfDeletion"), call.now)
    row.deleted_at = call.now
    _touch(call, row)
    return _done(call, row)


async def cancel_deletion(call: Call, caller: Caller, ocid: str) -> Response:
    row = await _load(call, caller, ocid, lock=True)
    _check_etag(call, row)
    if row.deleted_at is None:
        raise Refused("Conflict", "The secret is not pending deletion.", 409)
    row.deleted_at = None
    row.purge_at = None
    _touch(call, row)
    return _done(call, row)


async def change_compartment(call: Call, caller: Caller, ocid: str) -> Response:
    row = await _load(call, caller, ocid, lock=True)
    token = _token(call)
    if shape.replayed(row.settings.get("retry"), "changeCompartment", token, call.now):
        return _done(call, row)
    _check_etag(call, row)
    _open(row)
    compartment = shape.required_text(_body(call), "compartmentId", shape.ID_MAX)
    row.settings = {
        **row.settings,
        "compartmentId": compartment,
        "retry": shape.retry_record("changeCompartment", token, call.now),
    }
    _touch(call, row)
    return _done(call, row)


async def refuse_rotation(call: Call, caller: Caller, ocid: str) -> Response:
    await _load(call, caller, ocid)
    raise Refused("MethodNotImplemented", ROTATION, 501)


async def get_version(call: Call, caller: Caller, ocid: str, number: str) -> Response:
    row = await _load(call, caller, ocid)
    version = await _version(call, row, number)
    return _json(call, shape.version_json(version, shape.ocid(row.id)))


async def schedule_version_deletion(call: Call, caller: Caller, ocid: str, number: str) -> Response:
    row = await _load(call, caller, ocid, lock=True)
    _check_etag(call, row)
    _open(row)
    version = await _version(call, row, number)
    if shape.delete_at(version) is not None or not shape.readable(version, call.now):
        raise Refused("Conflict", "The version is already deleted or pending deletion.", 409)
    when = shape.deletion_time(_body(call).get("timeOfDeletion"), call.now)
    version.settings = {**version.settings, "deleteAt": shape.timestamp(when)}
    _touch(call, row)
    return _done(call, row)


async def cancel_version_deletion(call: Call, caller: Caller, ocid: str, number: str) -> Response:
    row = await _load(call, caller, ocid, lock=True)
    _check_etag(call, row)
    _open(row)
    version = await _version(call, row, number)
    if not shape.pending(version, call.now):
        raise Refused("Conflict", "The version is not pending deletion.", 409)
    version.settings = {key: value for key, value in version.settings.items() if key != "deleteAt"}
    _touch(call, row)
    return _done(call, row)


async def list_versions(call: Call, caller: Caller, ocid: str) -> Response:
    row = await _load(call, caller, ocid)
    query = _query(call)
    versions = _ordered_versions(query, await _versions(call.session, row.id))
    chunk, next_token = _paged(call, query, "versions", versions)
    secret_id = shape.ocid(row.id)
    body = [shape.version_json(version, secret_id) for version in chunk]
    return _json(call, body, next_page=next_token)


async def get_bundle(call: Call, caller: Caller, ocid: str) -> Response:
    row = await _load(call, caller, ocid)
    return await _bundle(call, row, _query(call))


async def get_by_name(call: Call, caller: Caller) -> Response:
    query = _query(call)
    name = query.get("secretName")
    vault = query.get("vaultId")
    if not name or not vault:
        raise Refused("MissingParameter", "secretName and vaultId are required.", 400)
    row = await _row_by_name(call, caller, vault, name)
    return await _bundle(call, row, query)


async def _bundle(call: Call, row: CloudSecret, query: dict[str, str]) -> Response:
    if row.deleted_at is not None:
        raise Refused("NotAuthorizedOrNotFound", "The secret is pending deletion.", 404)
    version = shape.pick(
        await _versions(call.session, row.id), shape.version_choice(query), call.now
    )
    if version is None or version.value is None or not shape.readable(version, call.now):
        raise Refused("NotAuthorizedOrNotFound", "The secret version does not exist.", 404)
    if shape.expired(row, version, call.now):
        raise Refused("NotAllowed", "The content has expired, and retrieval is blocked.", 403)
    plain = secret_store.open_value(
        auth.server_secret(call.settings), version.value, row.id, version.id
    )
    return _json(call, shape.bundle_json(version, shape.ocid(row.id), plain))


async def list_bundle_versions(call: Call, caller: Caller, ocid: str) -> Response:
    row = await _load(call, caller, ocid)
    query = _query(call)
    versions = _ordered_versions(query, await _versions(call.session, row.id))
    chunk, next_token = _paged(call, query, "bundles", versions)
    secret_id = shape.ocid(row.id)
    body = [shape.bundle_version_json(version, secret_id) for version in chunk]
    return _json(call, body, next_page=next_token)


async def purge_versions(session: AsyncSession, now: datetime) -> None:
    """Run by the background loop: destroys the versions whose deletion time has come."""
    rows = await session.scalars(
        select(CloudSecretVersion)
        .join(CloudSecret, CloudSecretVersion.secret_id == CloudSecret.id)
        .where(
            CloudSecret.cloud == "oracle",
            CloudSecretVersion.state == "ACTIVE",
            CloudSecretVersion.settings["deleteAt"].astext.isnot(None),
        )
    )
    for version in rows:
        gone = shape.delete_at(version)
        if gone is not None and gone <= now:
            version.value = None
            version.state = "DELETED"


MANAGEMENT: list[tuple[tuple[str, ...], dict[str, Handler]]] = [
    (("secrets",), {"POST": create_secret, "GET": list_secrets}),
    (("secrets", "*"), {"GET": get_secret, "PUT": update_secret}),
    (("secrets", "*", "actions", "scheduleDeletion"), {"POST": schedule_deletion}),
    (("secrets", "*", "actions", "cancelDeletion"), {"POST": cancel_deletion}),
    (("secrets", "*", "actions", "changeCompartment"), {"POST": change_compartment}),
    (("secrets", "*", "actions", "rotate"), {"POST": refuse_rotation}),
    (("secrets", "*", "actions", "cancelRotation"), {"POST": refuse_rotation}),
    (("secrets", "*", "version", "*"), {"GET": get_version}),
    (
        ("secrets", "*", "version", "*", "actions", "scheduleDeletion"),
        {"POST": schedule_version_deletion},
    ),
    (
        ("secrets", "*", "version", "*", "actions", "cancelDeletion"),
        {"POST": cancel_version_deletion},
    ),
    (("secrets", "*", "versions"), {"GET": list_versions}),
]
RETRIEVAL: list[tuple[tuple[str, ...], dict[str, Handler]]] = [
    (("secretbundles", "actions", "getByName"), {"POST": get_by_name}),
    (("secretbundles", "*"), {"GET": get_bundle}),
    (("secretbundles", "*", "versions"), {"GET": list_bundle_versions}),
]
