"""Google's secret calls: the secrets, in the global and the regional scope.

Every change locks the secret's row first, so two changes at once cannot both win. A delete is at
once: the secret and its versions are gone, and its name can be made again. The versions are in
google_versions.py.
"""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.expression import ColumnElement

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.secrets import google_filter
from app.cloud.secrets import google_path as p
from app.cloud.secrets import google_values as v
from app.models import CloudSecret, CloudSecretVersion

BATCH = 200

DEFAULT_PAGE = 1000

MAX_PAGE = 25000

SECRET_FIELDS = frozenset(
    {
        "name",
        "createTime",
        "state",
        "expireTime",
        "etag",
        "labels",
        "annotations",
        "replication",
        "ttl",
        "versionDestroyTtl",
        "rotation",
        "topics",
        "versionAliases",
        "secretType",
        "tags",
        "policyMember",
    }
)

IMMUTABLE = frozenset({"replication", "secretType", "tags", "name", "createTime", "state"})

UNSUPPORTED = frozenset({"rotation", "topics"})

MUTABLE = frozenset(
    {"labels", "annotations", "expireTime", "ttl", "versionDestroyTtl", "versionAliases"}
)

VERSION_FIELDS = frozenset({"etag"})

REPLICATION_FIELDS = frozenset({"automatic", "userManaged"})


def secret_name(scope: str, secret_id: str) -> str:
    return f"{scope}/secrets/{secret_id}"


def _alive(now: datetime) -> ColumnElement[bool]:
    return or_(CloudSecret.purge_at.is_(None), CloudSecret.purge_at > now)


async def find_row(session: AsyncSession, scope: str, secret_id: str) -> CloudSecret | None:
    return await session.scalar(
        select(CloudSecret).where(
            CloudSecret.cloud == "google", CloudSecret.scope == scope, CloudSecret.name == secret_id
        )
    )


async def secret_of(
    call: Call,
    caller: auth.Caller,
    route: p.Route,
    *,
    lock: bool,
    permission: str = "secretmanager.secrets.get",
) -> CloudSecret:
    """The secret of the route. A key outside its prefix is refused before the row is read."""
    secret_id = route.item or ""
    name = secret_name(route.place.scope, secret_id)
    if not caller.may_use_secret(secret_id):
        raise v.denied(permission, name)
    if lock:
        found = await secret_store.lock(call.session, "google", route.place.scope, secret_id)
    else:
        found = await find_row(call.session, route.place.scope, secret_id)
    if found is None or secret_store.removed(found, call.now):
        raise v.missing("Secret", name)
    return found


def check_etag(given: object, current: str) -> None:
    if given is not None and given != current:
        raise Refused("ABORTED", "The etag does not match. Read the resource again.", 409)


def _replication(value: object, regional: bool) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - REPLICATION_FIELDS:
        raise v.bad("replication must be automatic or userManaged.")
    if "userManaged" in value:
        raise v.unsupported("Replicas in chosen locations are not built on this server.")
    automatic = value.get("automatic") or {}
    if not isinstance(automatic, dict):
        raise v.bad("replication.automatic must be an object.")
    if "customerManagedEncryption" in automatic:
        raise v.unsupported(
            "Customer managed keys need Cloud KMS, which this server does not have."
        )
    return {"automatic": {}}


def _refuse_parts(body: dict[str, object]) -> None:
    if body.get("rotation") is not None:
        raise v.unsupported("Rotation sends messages to Pub/Sub topics, which this server lacks.")
    if body.get("topics"):
        raise v.unsupported("Pub/Sub topics are not built on this server.")
    if body.get("tags"):
        raise v.unsupported("Resource Manager tags are not built on this server.")


def _number(value: object, name: str) -> int:
    """A version given as its number or as its full name in this secret."""
    text = value if isinstance(value, str) else ""
    if text.startswith(f"{name}/versions/"):
        text = text[len(f"{name}/versions/") :]
    if not text.isdigit() or int(text) < 1:
        raise v.bad("An alias must name a version of this secret.")
    return int(text)


def _expiry(body: dict[str, object], now: datetime) -> datetime | None:
    if body.get("expireTime") is not None and body.get("ttl") is not None:
        raise v.bad("Give expireTime or ttl, not both.")
    if body.get("ttl") is not None:
        return now + timedelta(microseconds=v.parse_duration(body["ttl"], "ttl") // 1000)
    if body.get("expireTime") is None:
        return None
    expires = v.parse_time(body["expireTime"], "expireTime")
    if expires <= now:
        raise v.bad("expireTime must be in the future.")
    return expires


async def _aliases(session: AsyncSession, secret_row: CloudSecret, value: object) -> dict[str, int]:
    """Aliases name versions that exist now, so the alias always leads somewhere."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise v.bad("versionAliases must map an alias to a version.")
    if len(value) > v.MAX_ALIASES:
        raise v.bad(f"A secret can have at most {v.MAX_ALIASES} aliases.")
    name = secret_name(secret_row.scope, secret_row.name)
    found: dict[str, int] = {}
    for alias, ref in value.items():
        if not isinstance(alias, str) or v.ALIAS.fullmatch(alias) is None:
            raise v.bad(f"The alias {alias!r} is not valid.")
        if alias in v.RESERVED_ALIASES:
            raise v.bad(f"The alias {alias!r} is reserved.")
        number = _number(ref, name)
        count = await session.scalar(
            select(func.count()).where(
                CloudSecretVersion.secret_id == secret_row.id, CloudSecretVersion.number == number
            )
        )
        if not count:
            raise v.missing("SecretVersion", f"{name}/versions/{number}")
        found[alias] = number
    return found


async def _patch(
    session: AsyncSession,
    secret: CloudSecret,
    body: dict[str, object],
    paths: list[str],
    now: datetime,
) -> None:
    settings = dict(secret.settings)
    expires = secret.expires_at
    for path in paths:
        if path in IMMUTABLE:
            raise v.bad(f"{path} cannot be changed after the secret is made.")
        if path in UNSUPPORTED:
            raise v.unsupported(f"{path} is not built on this server.")
        if path not in MUTABLE:
            raise v.bad(f"updateMask has a field this resource does not have: {path}.")
    for path in paths:
        if path == "labels":
            settings["labels"] = v.labels_of(body.get("labels"))
        elif path == "annotations":
            settings["annotations"] = v.annotations_of(body.get("annotations"))
        elif path == "versionDestroyTtl":
            if body.get("versionDestroyTtl") is None:
                settings.pop("version_destroy_ttl", None)
            else:
                settings["version_destroy_ttl"] = v.parse_duration(
                    body["versionDestroyTtl"], "versionDestroyTtl"
                )
        elif path == "versionAliases":
            settings["version_aliases"] = await _aliases(
                session, secret, body.get("versionAliases")
            )
    if "expireTime" in paths or "ttl" in paths:
        expires = _expiry(body, now)
    secret.settings = settings
    secret.expires_at = expires
    secret.purge_at = expires
    secret.updated_at = now


async def create_secret(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    body = p.body(call.request)
    p.only(body, SECRET_FIELDS)
    secret_id = query.get("secretId")
    if not secret_id:
        raise v.bad("secretId is required.")
    secret_id = p.name_of(secret_id, "secret id")
    name = secret_name(route.place.scope, secret_id)
    if not caller.may_use_secret(secret_id):
        raise v.denied("secretmanager.secrets.create", route.place.scope)
    _refuse_parts(body)
    settings, expires = _new_settings(body, call.now, route.place.location is not None)
    if body.get("versionAliases"):
        raise v.bad("Add a version before giving it an alias.")
    session = call.session
    existing = await find_row(session, route.place.scope, secret_id)
    if existing is not None:
        if not secret_store.removed(existing, call.now):
            raise Refused("ALREADY_EXISTS", f"Secret [{name}] already exists.", 409)
        await session.delete(existing)
        await session.flush()
    row = CloudSecret(
        cloud="google",
        scope=route.place.scope,
        name=secret_id,
        settings=settings,
        expires_at=expires,
        purge_at=expires,
        created_at=call.now,
        updated_at=call.now,
    )
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        raise Refused("ALREADY_EXISTS", f"Secret [{name}] already exists.", 409) from None
    return v.secret_json(row, name)


def _new_settings(
    body: dict[str, object], now: datetime, regional: bool
) -> tuple[dict[str, Any], datetime | None]:
    settings: dict[str, Any] = {
        "labels": v.labels_of(body.get("labels")),
        "annotations": v.annotations_of(body.get("annotations")),
    }
    replication = _replication(body.get("replication"), regional)
    if replication is not None:
        settings["replication"] = replication
    elif not regional:
        settings["replication"] = {"automatic": {}}
    if body.get("versionDestroyTtl") is not None:
        settings["version_destroy_ttl"] = v.parse_duration(
            body["versionDestroyTtl"], "versionDestroyTtl"
        )
    if body.get("secretType") is not None:
        if not isinstance(body["secretType"], str) or body["secretType"] not in v.SECRET_TYPES:
            raise v.bad("secretType is not one of the types Google has.")
        settings["secret_type"] = body["secretType"]
    return settings, _expiry(body, now)


async def get_secret(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    secret = await secret_of(call, caller, route, lock=False)
    return v.secret_json(secret, secret_name(route.place.scope, secret.name))


async def update_secret(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    body = p.body(call.request)
    p.only(body, SECRET_FIELDS)
    paths = [p.camel(path.strip()) for path in query.get("updateMask", "").split(",")]
    paths = [path for path in paths if path]
    if not paths:
        raise v.bad("updateMask is required.")
    secret = await secret_of(
        call, caller, route, lock=True, permission="secretmanager.secrets.update"
    )
    check_etag(body.get("etag"), v.secret_etag(secret))
    await _patch(call.session, secret, body, paths, call.now)
    return v.secret_json(secret, secret_name(route.place.scope, secret.name))


async def list_secrets(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    scope = route.place.scope
    size = p.page_size(query, DEFAULT_PAGE, MAX_PAGE)
    match = google_filter.compile_filter(query.get("filter"))
    digest = secret_store.digest("secrets", scope, query.get("filter", ""))
    after = p.page_after(call, query, digest)
    if caller.secret_prefix is None:
        return {"secrets": [], "totalSize": 0}
    base = [CloudSecret.cloud == "google", CloudSecret.scope == scope, _alive(call.now)]
    if caller.secret_prefix:
        base.append(CloudSecret.name.startswith(caller.secret_prefix, autoescape=True))

    def keep(row: CloudSecret) -> bool:
        # The query already holds the prefix, so every row is one the key may see.
        return match is None or match(v.secret_record(row, secret_name(scope, row.name)))

    found, more = await scan(call, base, CloudSecret, keep, size, after)
    result: dict[str, Any] = {
        "secrets": [v.secret_json(row, secret_name(scope, row.name)) for row in found]
    }
    if more is not None:
        result["nextPageToken"] = p.page_token(call, digest, {"after": more})
    if match is None:
        result["totalSize"] = await call.session.scalar(select(func.count()).where(*base)) or 0
    return result


async def scan[T: (CloudSecret, CloudSecretVersion)](
    call: Call,
    base: list[ColumnElement[bool]],
    model: type[T],
    keep: Callable[[T], bool],
    size: int,
    after: int | None,
) -> tuple[list[T], int | None]:
    """Walks the rows from the newest, in batches, until a page is full and one more is known."""
    found: list[T] = []
    cursor = after
    while True:
        statement = select(model).where(*base).order_by(model.id.desc()).limit(BATCH)
        if cursor is not None:
            statement = statement.where(model.id < cursor)
        rows = list(await call.session.scalars(statement))
        for row in rows:
            if keep(row):
                found.append(row)
                if len(found) > size:
                    return found[:size], found[size - 1].id
        if len(rows) < BATCH:
            return found, None
        cursor = rows[-1].id


async def delete_secret(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    secret = await secret_of(
        call, caller, route, lock=True, permission="secretmanager.secrets.delete"
    )
    check_etag(query.get("etag") or None, v.secret_etag(secret))
    await call.session.delete(secret)
    return {}


async def refuse_rotation(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    raise v.unsupported("Managed rotation needs Cloud SQL, which this server does not have.")


async def refuse_iam(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    raise v.unsupported("Access policies are not built on this server.")
