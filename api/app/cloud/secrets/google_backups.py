"""Google's backups (regional only), operations and locations.

A backup is a copy of a secret and its versions, kept encrypted under the backup's own ids. Every
call that changes something answers with an operation that is already done, so nothing is polled.
"""

import re
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.cloud.secrets import google_filter
from app.cloud.secrets import google_path as p
from app.cloud.secrets import google_secrets as secrets
from app.cloud.secrets import google_values as v
from app.models import CloudSecret, CloudSecretVersion

BACKUP_FIELDS = frozenset(
    {
        "name",
        "sourceSecret",
        "sourceSecretCreateTime",
        "createTime",
        "updateTime",
        "versionCount",
        "labels",
        "etag",
        "state",
    }
)
RESTORE_FIELDS = frozenset({"destinationSecretId", "destinationSecretParent", "kmsKeyName"})
SOURCE = re.compile(r"projects/([^/]+)(?:/locations/([^/]+))?/secrets/([^/]+)")
PARENT = re.compile(r"projects/([^/]+)(?:/locations/([^/]+))?")
EMPTY = {"@type": "type.googleapis.com/google.protobuf.Empty"}
BACKUP_SORT = frozenset({"name", "create_time", "update_time", "source_secret"})


def _backup_name(place: p.Place, backup_id: str) -> str:
    return f"{place.scope}/backups/{backup_id}"


def _backup_json(row: CloudSecret, name: str) -> dict[str, Any]:
    settings = row.settings
    body: dict[str, Any] = {
        "name": name,
        "sourceSecret": settings["source_secret"],
        "sourceSecretCreateTime": settings["source_create_time"],
        "createTime": v.show_time(row.created_at),
        "updateTime": v.show_time(row.updated_at),
        "versionCount": settings["version_count"],
        "state": "ACTIVE",
        "etag": v.etag("backup", row.id, v.show_time(row.updated_at)),
    }
    if settings.get("labels"):
        body["labels"] = settings["labels"]
    return body


def _backup_record(row: CloudSecret, name: str) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": name,
        "source_secret": row.settings["source_secret"],
        "create_time": row.created_at,
        "update_time": row.updated_at,
        "state": "ACTIVE",
    }
    for item, value in row.settings.get("labels", {}).items():
        record[f"labels.{item}"] = value
    return record


def _typed(kind: str, body: dict[str, Any]) -> dict[str, Any]:
    return {"@type": v.TYPE_URL + kind} | body


async def _operation(
    session: AsyncSession, place: p.Place, response: dict[str, Any], secret_id: str, now: datetime
) -> dict[str, Any]:
    """An operation that is done, kept so that it can be read again. Visible to the keys that
    may see the secret it concerns."""
    op_id = uuid.uuid4().hex
    body = {"name": f"{place.scope}/operations/{op_id}", "done": True, "response": response}
    session.add(
        CloudSecret(
            cloud="google",
            scope=f"{place.scope}/operations",
            name=op_id,
            settings={"operation": body, "secret": secret_id},
            created_at=now,
            updated_at=now,
        )
    )
    return body


async def _copy_versions(
    session: AsyncSession,
    call: Call,
    source: CloudSecret,
    target: CloudSecret,
) -> int:
    """Copies the versions, with values sealed again under the target's ids. Returns how many are
    not destroyed."""
    key = auth.server_secret(call.settings)
    count = 0
    rows = await session.scalars(
        select(CloudSecretVersion)
        .where(CloudSecretVersion.secret_id == source.id)
        .order_by(CloudSecretVersion.number)
    )
    for old in rows:
        state = v.version_state(old, call.now)
        copy = CloudSecretVersion(
            secret_id=target.id,
            name=old.name,
            number=old.number,
            value=None,
            state=old.state,
            labels={},
            settings=dict(old.settings),
            created_at=old.created_at,
        )
        session.add(copy)
        await session.flush()
        if state != "DESTROYED" and old.value is not None:
            plain = secret_store.open_value(key, old.value, source.id, old.id)
            copy.value = secret_store.seal(key, plain, target.id, copy.id)
            count += 1
    return count


def _source(value: object, place: p.Place) -> tuple[p.Place, str]:
    match = SOURCE.fullmatch(value) if isinstance(value, str) else None
    if match is None:
        raise v.bad(
            "sourceSecret must be projects/p/secrets/s or projects/p/locations/l/secrets/s."
        )
    project, location, secret_id = match.groups()
    if project != place.project or (location not in (None, place.location)):
        raise v.missing("Secret", str(value))
    return p.Place(project, location), p.name_of(secret_id, "secret id")


async def create_backup(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    body = p.body(call.request)
    p.only(body, BACKUP_FIELDS)
    backup_id = query.get("backupId")
    if not backup_id:
        raise v.bad("backupId is required.")
    backup_id = p.name_of(backup_id, "backup id")
    source_place, source_id = _source(body.get("sourceSecret"), route.place)
    if not caller.may_use_secret(source_id):
        raise v.denied("secretmanager.backups.create", str(body.get("sourceSecret")))
    session = call.session
    source = await secrets.find_row(session, source_place.scope, source_id)
    if source is None or secret_store.removed(source, call.now):
        raise v.missing("Secret", str(body.get("sourceSecret")))
    scope = f"{route.place.scope}/backups"
    name = _backup_name(route.place, backup_id)
    if await _find_backup(session, scope, backup_id) is not None:
        raise Refused("ALREADY_EXISTS", f"Backup [{name}] already exists.", 409)
    settings = {
        "labels": v.labels_of(body.get("labels")),
        "source_secret": secrets.secret_name(source_place.scope, source_id),
        "source_create_time": v.show_time(source.created_at),
        "source_id": source_id,
        "secret": dict(source.settings),
    }
    row = CloudSecret(
        cloud="google",
        scope=scope,
        name=backup_id,
        settings=settings,
        created_at=call.now,
        updated_at=call.now,
    )
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        raise Refused("ALREADY_EXISTS", f"Backup [{name}] already exists.", 409) from None
    await session.flush()
    row.settings = row.settings | {
        "version_count": await _copy_versions(session, call, source, row)
    }
    body_json = _backup_json(row, name)
    return await _operation(session, route.place, _typed("Backup", body_json), source_id, call.now)


async def _find_backup(
    session: AsyncSession, scope: str, backup_id: str, lock: bool = False
) -> CloudSecret | None:
    statement = select(CloudSecret).where(
        CloudSecret.cloud == "google", CloudSecret.scope == scope, CloudSecret.name == backup_id
    )
    return await session.scalar(statement.with_for_update() if lock else statement)


async def _backup(
    call: Call, caller: auth.Caller, route: p.Route, *, lock: bool = False
) -> tuple[CloudSecret, str]:
    """The backup of the route, if the key may see its secret. Raises otherwise."""
    backup_id = route.item or ""
    name = _backup_name(route.place, backup_id)
    row = await _find_backup(call.session, f"{route.place.scope}/backups", backup_id, lock)
    if row is None:
        raise v.missing("Backup", name)
    if not caller.may_use_secret(row.settings["source_id"]):
        raise v.denied("secretmanager.backups.get", name)
    return row, name


async def get_backup(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    row, name = await _backup(call, caller, route)
    return _backup_json(row, name)


async def list_backups(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    size = p.page_size(query, 50, 1000)
    match = google_filter.compile_filter(query.get("filter"))
    order = google_filter.compile_order(query.get("orderBy"), BACKUP_SORT) or [
        ("create_time", True)
    ]
    digest = secret_store.digest("backups", route.place.scope, query.get("filter", ""), order)
    start = p.page_after(call, query, digest, key="offset") or 0
    scope = f"{route.place.scope}/backups"
    rows = await call.session.scalars(
        select(CloudSecret)
        .where(CloudSecret.cloud == "google", CloudSecret.scope == scope)
        .order_by(CloudSecret.id.desc())
    )
    records = []
    for row in rows:
        name = _backup_name(route.place, row.name)
        if not caller.may_use_secret(row.settings["source_id"]):
            continue
        record = _backup_record(row, name) | {"_row": row, "_name": name}
        if match is None or match(record):
            records.append(record)
    ordered = google_filter.sort_records(records, order)
    page = ordered[start : start + size]
    result: dict[str, Any] = {
        "backups": [_backup_json(item["_row"], item["_name"]) for item in page],
        "unreachable": [],
    }
    if start + size < len(ordered):
        result["nextPageToken"] = p.page_token(call, digest, {"offset": start + size})
    return result


async def update_backup(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    body = p.body(call.request)
    p.only(body, BACKUP_FIELDS)
    mask = [
        p.camel(path.strip()) for path in query.get("updateMask", "").split(",") if path.strip()
    ]
    if not mask:
        raise v.bad("updateMask is required.")
    row, name = await _backup(call, caller, route, lock=True)
    secrets.check_etag(body.get("etag"), _backup_json(row, name)["etag"])
    for path in mask:
        if path != "labels":
            raise v.bad(f"updateMask has a field a backup cannot change: {path}.")
    row.settings = row.settings | {"labels": v.labels_of(body.get("labels"))}
    row.updated_at = call.now
    return await _operation(
        call.session,
        route.place,
        _typed("Backup", _backup_json(row, name)),
        row.settings["source_id"],
        call.now,
    )


async def delete_backup(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    row, name = await _backup(call, caller, route, lock=True)
    secrets.check_etag(query.get("etag") or None, _backup_json(row, name)["etag"])
    source_id = row.settings["source_id"]
    await call.session.delete(row)
    return await _operation(call.session, route.place, EMPTY, source_id, call.now)


async def restore_backup(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    body = p.body(call.request)
    p.only(body, RESTORE_FIELDS)
    if body.get("kmsKeyName") is not None:
        raise v.unsupported(
            "Customer managed keys need Cloud KMS, which this server does not have."
        )
    target_id = body.get("destinationSecretId")
    if not isinstance(target_id, str) or not target_id:
        raise v.bad("destinationSecretId is required.")
    target_id = p.name_of(target_id, "secret id")
    parent = body.get("destinationSecretParent")
    match = PARENT.fullmatch(parent) if isinstance(parent, str) else None
    if match is None:
        raise v.bad("destinationSecretParent must be projects/p or projects/p/locations/l.")
    project, location = match.groups()
    if location not in (None, call.settings.cloud_region):
        raise v.missing("Location", f"projects/{project}/locations/{location}")
    target_place = p.Place(project, location)
    row, _ = await _backup(call, caller, route)
    if not caller.may_use_secret(target_id):
        raise v.denied("secretmanager.secrets.create", target_place.scope)
    session = call.session
    existing = await secrets.find_row(session, target_place.scope, target_id)
    if existing is not None:
        if not secret_store.removed(existing, call.now):
            raise Refused(
                "ALREADY_EXISTS",
                f"Secret [{secrets.secret_name(target_place.scope, target_id)}] already exists.",
                409,
            )
        await session.delete(existing)
        await session.flush()
    secret = CloudSecret(
        cloud="google",
        scope=target_place.scope,
        name=target_id,
        settings=dict(row.settings["secret"]),
        created_at=call.now,
        updated_at=call.now,
    )
    session.add(secret)
    await session.flush()
    await _copy_versions(session, call, row, secret)
    name = secrets.secret_name(target_place.scope, target_id)
    response = _typed("Secret", v.secret_json(secret, name))
    return await _operation(session, route.place, response, target_id, call.now)


async def _operations(
    call: Call, caller: auth.Caller, route: p.Route, only: str | None = None
) -> list[CloudSecret]:
    statement = select(CloudSecret).where(
        CloudSecret.cloud == "google", CloudSecret.scope == f"{route.place.scope}/operations"
    )
    if only is not None:
        statement = statement.where(CloudSecret.name == only)
    rows = await call.session.scalars(statement.order_by(CloudSecret.id.desc()))
    return [row for row in rows if caller.may_use_secret(row.settings["secret"])]


async def list_operations(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    size = p.page_size(query, 50, 1000)
    match = google_filter.compile_filter(query.get("filter"))
    digest = secret_store.digest("operations", route.place.scope, query.get("filter", ""))
    start = p.page_after(call, query, digest, key="offset") or 0
    items = []
    for row in await _operations(call, caller, route):
        body = row.settings["operation"]
        if match is None or match({"name": body["name"], "done": True}):
            items.append(body)
    result: dict[str, Any] = {"operations": items[start : start + size], "unreachable": []}
    if start + size < len(items):
        result["nextPageToken"] = p.page_token(call, digest, {"offset": start + size})
    return result


async def _operation_row(call: Call, caller: auth.Caller, route: p.Route) -> CloudSecret:
    found = await _operations(call, caller, route, only=route.item)
    if not found:
        raise v.missing("Operation", f"{route.place.scope}/operations/{route.item}")
    return found[0]


async def get_operation(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    return (await _operation_row(call, caller, route)).settings["operation"]


async def cancel_operation(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    await _operation_row(call, caller, route)
    raise Refused(
        "FAILED_PRECONDITION", "The operation is already done, so it cannot be cancelled.", 400
    )


def _location(project: str, region: str) -> dict[str, Any]:
    return {
        "name": f"projects/{project}/locations/{region}",
        "locationId": region,
        "displayName": region,
        "labels": {},
        "metadata": {},
    }


async def get_location(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    return _location(route.place.project, call.settings.cloud_region)


async def list_locations(call: Call, caller: auth.Caller, route: p.Route) -> dict[str, Any]:
    query = p.query(call.request)
    size = p.page_size(query, 50, 1000)
    match = google_filter.compile_filter(query.get("filter"))
    digest = secret_store.digest("locations", route.place.project, query.get("filter", ""))
    start = p.page_after(call, query, digest, key="offset") or 0
    found = [_location(route.place.project, call.settings.cloud_region)]
    if match is not None:
        found = [
            item
            for item in found
            if match(
                {
                    "name": item["name"],
                    "locationId": item["locationId"],
                    "displayName": item["displayName"],
                }
            )
        ]
    return {"locations": found[start : start + size]}
