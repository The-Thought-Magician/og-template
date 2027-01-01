"""The Key Vault secret calls: set, get, update, delete, list, versions, backup and restore, and the
deleted-secret calls (get, list, recover and purge).

A secret is a row of cloud_secrets, with scope "" because this server is the vault, and each version
is a row of cloud_secret_versions. A deleted secret keeps its row for 90 days, then the row goes.
The time rules are checked at every read, so nothing is read past its time.
"""

import base64
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

from cryptography.fernet import InvalidToken
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth, secret_store
from app.cloud.auth import box
from app.cloud.call import Call, Refused
from app.cloud.secrets import azure_bodies as bodies
from app.models import CloudSecret, CloudSecretVersion

CLOUD = "azure"
RETAIN = timedelta(days=bodies.RECOVERY_DAYS)
BACKUP_KIND = "azure-secret-backup"
NOT_FOUND = Refused(
    "SecretNotFound", "A secret with this name was not found in this key vault.", 404
)


async def run(call: Call, caller: auth.Caller) -> Response:
    params = bodies.query(call)
    bodies.check_api_version(params)
    parts = [unquote(part) for part in call.request.raw_path.lstrip("/").split("/")]
    match (call.request.method, parts):
        case ("GET", ["secrets"]):
            return await _list(call, caller, params, deleted=False)
        case ("POST", ["secrets", "restore"]):
            return await _restore(call, caller)
        case ("PUT", ["secrets", name]):
            return await _set(call, caller, name)
        case ("GET", ["secrets", name] | ["secrets", name, ""]):
            return await _get(call, caller, name, None)
        case ("GET", ["secrets", name, "versions"]):
            return await _versions(call, caller, params, name)
        case ("GET", ["secrets", name, version]):
            return await _get(call, caller, name, version)
        case ("PATCH", ["secrets", name, version]):
            return await _update(call, caller, name, version)
        case ("DELETE", ["secrets", name]):
            return await _delete(call, caller, name)
        case ("POST", ["secrets", name, "backup"]):
            return await _backup(call, caller, name)
        case ("GET", ["deletedsecrets"]):
            return await _list(call, caller, params, deleted=True)
        case ("GET", ["deletedsecrets", name]):
            return await _get_deleted(call, caller, name)
        case ("DELETE", ["deletedsecrets", name]):
            return await _purge(call, caller, name)
        case ("POST", ["deletedsecrets", name, "recover"]):
            return await _recover(call, caller, name)
    raise Refused("NotFound", "There is no Key Vault call at this address.", 404)


def _allowed(caller: auth.Caller, name: str) -> None:
    if not caller.may_use_secret(name):
        raise Refused("Forbidden", "The key is not allowed to use this secret.", 403)


def _base(call: Call) -> str:
    return auth.public_url(call.settings)


def _server(call: Call) -> str:
    return auth.server_secret(call.settings)


async def _find(
    session: AsyncSession, name: str, now: datetime, *, deleted: bool, lock: bool
) -> CloudSecret:
    """The secret with this name, if it is deleted or not as asked. `lock` holds it for a change."""
    stmt = select(CloudSecret).where(
        CloudSecret.cloud == CLOUD, CloudSecret.scope == "", CloudSecret.name == name
    )
    if lock:
        stmt = stmt.with_for_update()
    row = await session.scalar(stmt)
    if row is None or secret_store.removed(row, now) or (row.deleted_at is not None) != deleted:
        raise NOT_FOUND
    return row


async def _for_set(session: AsyncSession, name: str, now: datetime) -> CloudSecret:
    """The row a new version goes into, made if the name is free. Two at once wait on one row."""
    row = await secret_store.lock(session, CLOUD, "", name)
    if row is not None and secret_store.removed(row, now):
        await session.delete(row)
        await session.flush()
        row = None
    if row is None:
        # Insert-or-nothing, then lock: a second request waits here instead of failing on the key.
        await session.execute(
            insert(CloudSecret)
            .values(cloud=CLOUD, scope="", name=name)
            .on_conflict_do_nothing(index_elements=["cloud", "scope", "name"])
        )
        row = await secret_store.lock(session, CLOUD, "", name)
    if row is None:
        raise Refused("Conflict", "The secret changed at the same time. Try again.", 409)
    if row.deleted_at is not None:
        raise Refused(
            "ObjectIsDeletedButRecoverable",
            "The secret is deleted and can be recovered, so its name stays in use until purged.",
            409,
        )
    return row


async def _versions_of(session: AsyncSession, secret: CloudSecret) -> list[CloudSecretVersion]:
    rows = await session.scalars(
        select(CloudSecretVersion)
        .where(CloudSecretVersion.secret_id == secret.id)
        .order_by(CloudSecretVersion.number)
    )
    return list(rows)


def _version(versions: list[CloudSecretVersion], version_name: str | None) -> CloudSecretVersion:
    if version_name is None:
        # Every secret has a version: a set makes one in the same transaction as the secret.
        return versions[-1]
    found = next((version for version in versions if version.name == version_name), None)
    if found is None:
        raise NOT_FOUND
    return found


def _expired(version: CloudSecretVersion, now: datetime) -> bool:
    exp = version.settings["exp"]
    return exp is not None and now.timestamp() >= exp


def _disabled(version: CloudSecretVersion, now: datetime) -> bool:
    # Disabled counts from the not-before time on; before it, a read is allowed, as in the cloud.
    nbf = version.settings["nbf"]
    return not version.settings["enabled"] and (nbf is None or now.timestamp() >= nbf)


def _check_readable(version: CloudSecretVersion, now: datetime) -> None:
    if _expired(version, now):
        raise Refused("Forbidden", "The secret has expired and cannot be read.", 403)
    if _disabled(version, now):
        raise Refused("Forbidden", "The secret is disabled and cannot be read now.", 403)


def _value(call: Call, secret: CloudSecret, version: CloudSecretVersion) -> str:
    # Azure never destroys a version's value; only a purge removes the whole secret.
    assert version.value is not None
    plain = secret_store.open_value(_server(call), version.value, secret.id, version.id)
    return plain.decode()


def _readable_value(call: Call, secret: CloudSecret, version: CloudSecretVersion) -> str | None:
    """The value if the caller may read it now, else None (for answers that only show metadata)."""
    if _expired(version, call.now) or _disabled(version, call.now):
        return None
    return _value(call, secret, version)


async def _latest(session: AsyncSession, ids: list[int]) -> dict[int, CloudSecretVersion]:
    if not ids:
        return {}
    rows = await session.scalars(
        select(CloudSecretVersion)
        .where(CloudSecretVersion.secret_id.in_(ids))
        .order_by(CloudSecretVersion.secret_id, CloudSecretVersion.number)
    )
    latest: dict[int, CloudSecretVersion] = {}
    for version in rows:
        latest[version.secret_id] = version
    return latest


def _cursor(call: Call, digest: str, token: str | None) -> dict[str, Any]:
    """The position a next token names, or none for the first page. Another list's token fails."""
    if token is None:
        return {}
    try:
        return secret_store.open_page(_server(call), token, CLOUD, digest)
    except secret_store.PageError as error:
        raise Refused("BadParameter", str(error), 400) from None


async def _set(call: Call, caller: auth.Caller, name: str) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    data = bodies.read_object(call.request.body)
    value = bodies.new_value(data)
    settings = bodies.fresh(call.now) | bodies.changes(data)
    secret = await _for_set(call.session, name, call.now)
    versions = await _versions_of(call.session, secret)
    number = versions[-1].number + 1 if versions else 1
    version = CloudSecretVersion(
        secret_id=secret.id,
        name=uuid.uuid4().hex,
        number=number,
        state="active",
        settings=settings,
        created_at=call.now,
    )
    call.session.add(version)
    await call.session.flush()
    version.value = secret_store.seal(_server(call), value.encode(), secret.id, version.id)
    secret.updated_at = call.now
    return bodies.reply(bodies.bundle(_base(call), name, version, value))


async def _get(call: Call, caller: auth.Caller, name: str, version_name: str | None) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    secret = await _find(call.session, name, call.now, deleted=False, lock=False)
    version = _version(await _versions_of(call.session, secret), version_name or None)
    _check_readable(version, call.now)
    value = _value(call, secret, version)
    return bodies.reply(bodies.bundle(_base(call), name, version, value))


async def _update(call: Call, caller: auth.Caller, name: str, version_name: str) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    changes = bodies.changes(bodies.read_object(call.request.body))
    secret = await _find(call.session, name, call.now, deleted=False, lock=True)
    version = _version(await _versions_of(call.session, secret), version_name)
    version.settings = version.settings | changes | {"updated": bodies.unix(call.now)}
    secret.updated_at = call.now
    value = _readable_value(call, secret, version)
    return bodies.reply(bodies.bundle(_base(call), name, version, value))


async def _delete(call: Call, caller: auth.Caller, name: str) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    secret = await _find(call.session, name, call.now, deleted=False, lock=True)
    purge = call.now + RETAIN
    secret.deleted_at = call.now
    secret.purge_at = purge
    secret.updated_at = call.now
    latest = _version(await _versions_of(call.session, secret), None)
    return bodies.reply(bodies.deleted_bundle(_base(call), name, latest, call.now, purge))


async def _get_deleted(call: Call, caller: auth.Caller, name: str) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    secret = await _find(call.session, name, call.now, deleted=True, lock=False)
    latest = _version(await _versions_of(call.session, secret), None)
    deleted, purge = _times(secret)
    return bodies.reply(bodies.deleted_bundle(_base(call), name, latest, deleted, purge))


async def _recover(call: Call, caller: auth.Caller, name: str) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    secret = await _find(call.session, name, call.now, deleted=True, lock=True)
    secret.deleted_at = None
    secret.purge_at = None
    secret.updated_at = call.now
    latest = _version(await _versions_of(call.session, secret), None)
    value = _readable_value(call, secret, latest)
    return bodies.reply(bodies.bundle(_base(call), name, latest, value))


async def _purge(call: Call, caller: auth.Caller, name: str) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    secret = await _find(call.session, name, call.now, deleted=True, lock=True)
    await call.session.delete(secret)
    return Response(status_code=204)


async def _list(
    call: Call, caller: auth.Caller, params: dict[str, list[str]], *, deleted: bool
) -> Response:
    path = "/deletedsecrets" if deleted else "/secrets"
    size = bodies.page_size(params)
    digest = secret_store.digest(path, size, caller.secret_prefix)
    after = _cursor(call, digest, bodies.one(params, "$skiptoken")).get("after")
    if caller.secret_prefix is None:
        found: list[CloudSecret] = []
    else:
        found = await _list_rows(call, caller.secret_prefix, after, size + 1, deleted)
    more = len(found) > size
    found = found[:size]
    latest = await _latest(call.session, [secret.id for secret in found])
    items = [_item(call, secret, latest[secret.id], deleted) for secret in found]
    body: dict[str, Any] = {"value": items}
    if more:
        token = secret_store.seal_page(_server(call), CLOUD, digest, {"after": found[-1].name})
        body["nextLink"] = bodies.next_link(
            _base(call), path, bodies.one(params, "api-version"), size, token
        )
    return bodies.reply(body)


async def _list_rows(
    call: Call, prefix: str, after: str | None, limit: int, deleted: bool
) -> list[CloudSecret]:
    stmt = select(CloudSecret).where(CloudSecret.cloud == CLOUD, CloudSecret.scope == "")
    if deleted:
        stmt = stmt.where(CloudSecret.deleted_at.is_not(None), CloudSecret.purge_at > call.now)
    else:
        stmt = stmt.where(CloudSecret.deleted_at.is_(None))
    if prefix:
        stmt = stmt.where(CloudSecret.name.startswith(prefix, autoescape=True))
    if after is not None:
        stmt = stmt.where(CloudSecret.name > after)
    rows = await call.session.scalars(stmt.order_by(CloudSecret.name).limit(limit))
    return list(rows)


def _times(secret: CloudSecret) -> tuple[datetime, datetime]:
    """The delete and purge times of a deleted secret, which both exist by then."""
    assert secret.deleted_at is not None and secret.purge_at is not None
    return secret.deleted_at, secret.purge_at


def _item(
    call: Call, secret: CloudSecret, version: CloudSecretVersion, deleted: bool
) -> dict[str, Any]:
    if deleted:
        when, purge = _times(secret)
        return bodies.deleted_item(_base(call), secret.name, version, when, purge)
    return bodies.item(_base(call), secret.name, version, versioned=False)


async def _versions(
    call: Call, caller: auth.Caller, params: dict[str, list[str]], name: str
) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    size = bodies.page_size(params)
    path = f"/secrets/{name}/versions"
    digest = secret_store.digest(path, size)
    after = _cursor(call, digest, bodies.one(params, "$skiptoken")).get("after")
    secret = await _find(call.session, name, call.now, deleted=False, lock=False)
    stmt = select(CloudSecretVersion).where(CloudSecretVersion.secret_id == secret.id)
    if after is not None:
        stmt = stmt.where(CloudSecretVersion.number > after)
    rows = list(
        await call.session.scalars(stmt.order_by(CloudSecretVersion.number).limit(size + 1))
    )
    more = len(rows) > size
    rows = rows[:size]
    items = [bodies.item(_base(call), name, version, versioned=True) for version in rows]
    body: dict[str, Any] = {"value": items}
    if more:
        token = secret_store.seal_page(_server(call), CLOUD, digest, {"after": rows[-1].number})
        body["nextLink"] = bodies.next_link(
            _base(call), path, bodies.one(params, "api-version"), size, token
        )
    return bodies.reply(body)


async def _backup(call: Call, caller: auth.Caller, name: str) -> Response:
    bodies.check_name(name)
    _allowed(caller, name)
    secret = await _find(call.session, name, call.now, deleted=False, lock=False)
    versions = await _versions_of(call.session, secret)
    entries: list[dict[str, Any]] = []
    for version in versions:
        _check_readable(version, call.now)
        entries.append(
            {
                "name": version.name,
                "number": version.number,
                "created": bodies.unix(version.created_at),
                "settings": version.settings,
                "value": _value(call, secret, version),
            }
        )
    plain = json.dumps(
        {"kind": BACKUP_KIND, "name": name, "versions": entries}, sort_keys=True
    ).encode()
    blob = box(_server(call)).encrypt(plain)
    return bodies.reply({"value": base64.urlsafe_b64encode(blob).decode()})


def _unseal(call: Call, text: object) -> dict[str, Any]:
    """Opens a backup. A blob from another key, or not a backup, is refused without its contents."""
    refused = Refused("BadParameter", "The backup is not valid.")
    if not isinstance(text, str):
        raise refused
    try:
        blob = base64.urlsafe_b64decode(text.encode())
        plain = box(_server(call)).decrypt(blob)
        data: object = json.loads(plain)
    except (ValueError, InvalidToken):
        raise refused from None
    if not isinstance(data, dict) or data.get("kind") != BACKUP_KIND:
        raise refused
    if not isinstance(data.get("name"), str) or not isinstance(data.get("versions"), list):
        raise refused
    return data


async def _restore(call: Call, caller: auth.Caller) -> Response:
    text = bodies.read_object(call.request.body).get("value")
    backup = _unseal(call, text)
    name = bodies.check_name(backup["name"])
    _allowed(caller, name)
    secret = await _for_set(call.session, name, call.now)
    if await _versions_of(call.session, secret):
        raise Refused("Conflict", "A secret with this name already exists.", 409)
    latest: CloudSecretVersion | None = None
    for entry in backup["versions"]:
        latest = await _restore_version(call, secret, entry)
    if latest is None:
        raise Refused("BadParameter", "The backup is not valid.")
    value = _readable_value(call, secret, latest)
    return bodies.reply(bodies.bundle(_base(call), name, latest, value))


async def _restore_version(call: Call, secret: CloudSecret, entry: object) -> CloudSecretVersion:
    """One version of a backup, with its ids new and its value sealed for them."""
    if not isinstance(entry, dict) or not isinstance(entry.get("value"), str):
        raise Refused("BadParameter", "The backup is not valid.")
    if not all(isinstance(entry.get(key), int) for key in ("number", "created")):
        raise Refused("BadParameter", "The backup is not valid.")
    if not isinstance(entry.get("settings"), dict) or not isinstance(entry.get("name"), str):
        raise Refused("BadParameter", "The backup is not valid.")
    version = CloudSecretVersion(
        secret_id=secret.id,
        name=entry["name"],
        number=entry["number"],
        state="active",
        settings=entry["settings"],
        created_at=datetime.fromtimestamp(entry["created"], UTC),
    )
    call.session.add(version)
    await call.session.flush()
    version.value = secret_store.seal(_server(call), entry["value"].encode(), secret.id, version.id)
    return version
