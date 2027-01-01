"""Amazon's operations on secrets themselves: make, describe, change, schedule for deletion,
restore, tag, list and batch read. Values and their labels are in aws_values.py."""

from datetime import timedelta
from typing import Any

from sqlalchemy.exc import IntegrityError

from app.cloud import secret_store
from app.cloud.call import Refused
from app.cloud.secrets.aws_common import (
    CLOUD,
    CURRENT,
    Ask,
    Body,
    Params,
    arn,
    epoch,
    flag,
    invalid,
    live,
    new_name,
    new_suffix,
    number,
    page,
    page_position,
    reject,
    reject_keys,
    reject_replicas,
    reject_sharing,
    secret_entry,
    secret_named,
    secret_rows,
    string,
    strings,
    unsupported,
    versions_by_secret,
    visible,
)
from app.cloud.secrets.aws_values import (
    live_versions,
    payload,
    put_value,
    same_value,
    select_version,
    value_body,
)
from app.models import CloudSecret

FILTER_KEYS = (
    "name",
    "description",
    "tag-key",
    "tag-value",
    "primary-region",
    "owning-service",
    "all",
)
SORT_KEYS = ("created-date", "last-accessed-date", "last-changed-date", "name")
Key = tuple[str | float, str]


def text(params: Params, key: str, low: int = 0, high: int | None = None) -> str:
    """A required string."""
    value = string(params, key, low, high, required=True)
    assert value is not None
    return value


def _secret_id(params: Params) -> str:
    return text(params, "SecretId", 1, 2048)


def _set_or_drop(settings: dict[str, Any], key: str, value: str | None) -> None:
    """An empty string clears the setting, as Amazon does."""
    if value is None:
        return
    if value == "":
        settings.pop(key, None)
    else:
        settings[key] = value


def tags_param(params: Params, key: str = "Tags") -> list[dict[str, str]] | None:
    raw = params.get(key)
    if raw is None:
        return None
    if not isinstance(raw, list):
        raise Refused("ValidationException", f"{key} must be a list.")
    tags: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise Refused("ValidationException", f"{key} holds an item of the wrong type.")
        name = text(item, "Key", 1, 128)
        if name in seen:
            raise invalid("A tag key is given more than once in one call.")
        seen.add(name)
        tags.append({"Key": name, "Value": string(item, "Value", 0, 256) or ""})
    return tags


def _filters(params: Params) -> list[tuple[str, list[str]]]:
    raw = params.get("Filters")
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 10:
        raise Refused("ValidationException", "Filters holds too many items.")
    found: list[tuple[str, list[str]]] = []
    for item in raw:
        if not isinstance(item, dict):
            raise Refused("ValidationException", "Filters holds an item of the wrong type.")
        key = text(item, "Key", 1, 64)
        if key not in FILTER_KEYS:
            raise Refused("ValidationException", "A filter Key is not one of the allowed names.")
        values = strings(item, "Values", 1, 10, 1, 256)
        if values is None:
            raise Refused("ValidationException", "A filter needs Values.")
        found.append((key, values))
    return found


def _choice(params: Params, key: str, allowed: tuple[str, ...], default: str) -> str:
    value = string(params, key, 1, 32)
    if value is None:
        return default
    if value not in allowed:
        raise Refused("ValidationException", f"{key} is not one of the allowed values.")
    return value


def _hit(ask: Ask, row: CloudSecret, key: str, want: str) -> bool:
    settings = row.settings
    tags: list[dict[str, str]] = settings.get("tags", [])
    description: str = settings.get("description", "")
    if key == "name":
        return row.name.startswith(want)
    if key == "description":
        return description.startswith(want)
    if key == "tag-key":
        return any(tag["Key"].startswith(want) for tag in tags)
    if key == "tag-value":
        return any(tag["Value"].startswith(want) for tag in tags)
    if key == "primary-region":
        return ask.call.settings.cloud_region.startswith(want)
    if key == "owning-service":
        # No other service owns a secret here.
        return False
    # all: the name, the description, and the tag keys and values.
    return (
        row.name.startswith(want)
        or description.startswith(want)
        or any(tag["Key"].startswith(want) or tag["Value"].startswith(want) for tag in tags)
    )


def _sort_value(row: CloudSecret, by: str) -> str | float:
    if by == "name":
        return row.name
    if by == "last-changed-date":
        return epoch(row.updated_at)
    # created-date, and last-accessed-date, which this server does not track.
    return epoch(row.created_at)


async def _ordered(
    ask: Ask, planned: bool, filters: list[tuple[str, list[str]]], by: str, order: str
) -> list[tuple[Key, CloudSecret]]:
    """The secrets this key may see that match the filters, in order. Each has a key for paging."""
    found: list[tuple[Key, CloudSecret]] = []
    for row in await secret_rows(ask.session):
        if not ask.caller.may_use_secret(row.name) or secret_store.removed(row, ask.now):
            continue
        if row.deleted_at is not None and not planned:
            continue
        if not all(any(_hit(ask, row, key, want) for want in values) for key, values in filters):
            continue
        found.append(((_sort_value(row, by), row.name), row))
    desc = order == "desc"
    found.sort(key=lambda item: item[0], reverse=desc)
    return found


def _window(
    ask: Ask,
    parts: tuple[object, ...],
    token: str | None,
    limit: int,
    ordered: list[tuple[Key, CloudSecret]],
    desc: bool,
) -> tuple[list[tuple[Key, CloudSecret]], str | None]:
    """One page, and the token for the next one if more is left."""
    if token is not None:
        position = page_position(ask, token, parts)
        start: Key = (position["v"], position["n"])
        ordered = [item for item in ordered if (item[0] < start if desc else item[0] > start)]
    shown = ordered[:limit]
    next_token = None
    if len(ordered) > limit:
        last = shown[-1][0]
        next_token = page(ask, parts, {"v": last[0], "n": last[1]})
    return shown, next_token


async def create_secret(ask: Ask) -> Body:
    params = ask.params
    reject(params, ("KmsKeyId",), reject_keys())
    reject(params, ("AddReplicaRegions", "ForceOverwriteReplicaSecret"), reject_replicas())
    reject(params, ("CrossAccountPrimaryARN",), reject_sharing())
    name = new_name(params)
    if not ask.caller.may_use_secret(name):
        raise Refused("AccessDeniedException", "This key is not allowed to use that secret.")
    description = string(params, "Description", 0, 2048)
    kind = string(params, "Type", 0, 256)
    tags = tags_param(params)
    token = string(params, "ClientRequestToken", 32, 64)
    data = payload(params)
    session = ask.session
    row = await secret_store.lock(session, CLOUD, "", name)
    if row is not None and secret_store.removed(row, ask.now):
        await session.delete(row)
        await session.flush()
        row = None
    if row is not None:
        if row.deleted_at is not None:
            raise unsupported(
                "You can't create this secret because a secret with this name is already "
                "scheduled for deletion."
            )
        if token is not None and data is not None:
            versions = (await versions_by_secret(session, [row]))[row.id]
            same = next((v for v in versions if v.name == token), None)
            if same is not None and same_value(ask, row, same, data):
                return {
                    "ARN": arn(ask.call, name, row.settings["suffix"]),
                    "Name": name,
                    "VersionId": same.name,
                }
        raise Refused(
            "ResourceExistsException", f"The operation failed because the secret {name} exists."
        )
    settings: dict[str, Any] = {"suffix": new_suffix()}
    _set_or_drop(settings, "description", description)
    _set_or_drop(settings, "type", kind)
    settings["tags"] = tags or []
    row = CloudSecret(
        cloud=CLOUD,
        scope="",
        name=name,
        settings=settings,
        created_at=ask.now,
        updated_at=ask.now,
    )
    session.add(row)
    try:
        await session.flush()
    except IntegrityError:
        # Another call made the same name between the lock and the insert.
        raise Refused(
            "ResourceExistsException", f"The operation failed because the secret {name} exists."
        ) from None
    body: Body = {"ARN": arn(ask.call, name, settings["suffix"]), "Name": name}
    if data is not None:
        version = await put_value(ask, row, data, token, [CURRENT])
        body["VersionId"] = version.name
    return body


async def describe_secret(ask: Ask) -> Body:
    row = await secret_named(ask, _secret_id(ask.params))
    versions = (await versions_by_secret(ask.session, [row]))[row.id]
    body = secret_entry(ask.call, row, visible(versions, ask.now))
    body["RotationEnabled"] = False
    return body


async def update_secret(ask: Ask) -> Body:
    params = ask.params
    reject(params, ("KmsKeyId",), reject_keys())
    row = await secret_named(ask, _secret_id(params), lock=True)
    live(row)
    description = string(params, "Description", 0, 2048)
    kind = string(params, "Type", 0, 256)
    token = string(params, "ClientRequestToken", 32, 64)
    data = payload(params)
    if token is not None and data is None:
        raise unsupported("ClientRequestToken needs a new SecretString or SecretBinary.")
    settings = dict(row.settings)
    _set_or_drop(settings, "description", description)
    _set_or_drop(settings, "type", kind)
    row.settings = settings
    if description is not None or kind is not None:
        row.updated_at = ask.now
    body: Body = {"ARN": arn(ask.call, row.name, settings["suffix"]), "Name": row.name}
    if data is not None:
        version = await put_value(ask, row, data, token, [CURRENT])
        body["VersionId"] = version.name
    return body


async def delete_secret(ask: Ask) -> Body:
    params = ask.params
    row = await secret_named(ask, _secret_id(params), lock=True)
    live(row)
    window = number(params, "RecoveryWindowInDays", 7, 30)
    force = flag(params, "ForceDeleteWithoutRecovery")
    if force and window is not None:
        raise invalid("Give RecoveryWindowInDays or ForceDeleteWithoutRecovery, not both.")
    when = ask.now if force else ask.now + timedelta(days=window or 30)
    row.deleted_at = ask.now
    row.purge_at = when
    return {
        "ARN": arn(ask.call, row.name, row.settings["suffix"]),
        "Name": row.name,
        "DeletionDate": epoch(when),
    }


async def restore_secret(ask: Ask) -> Body:
    row = await secret_named(ask, _secret_id(ask.params), lock=True)
    if row.deleted_at is not None:
        row.deleted_at = None
        row.purge_at = None
        row.updated_at = ask.now
    return {"ARN": arn(ask.call, row.name, row.settings["suffix"]), "Name": row.name}


async def tag_resource(ask: Ask) -> Body:
    params = ask.params
    row = await secret_named(ask, _secret_id(params), lock=True)
    live(row)
    new = tags_param(params)
    if new is None:
        raise Refused("ValidationException", "Tags is required.")
    merged: dict[str, str] = {t["Key"]: t["Value"] for t in row.settings.get("tags", [])}
    merged.update({t["Key"]: t["Value"] for t in new})
    row.settings = {
        **row.settings,
        "tags": [{"Key": key, "Value": value} for key, value in merged.items()],
    }
    row.updated_at = ask.now
    return {}


async def untag_resource(ask: Ask) -> Body:
    params = ask.params
    row = await secret_named(ask, _secret_id(params), lock=True)
    live(row)
    keys = strings(params, "TagKeys", 1, 10000, 1, 128)
    if keys is None:
        raise Refused("ValidationException", "TagKeys is required.")
    kept = [t for t in row.settings.get("tags", []) if t["Key"] not in keys]
    row.settings = {**row.settings, "tags": kept}
    row.updated_at = ask.now
    return {}


async def list_secrets(ask: Ask) -> Body:
    params = ask.params
    planned = flag(params, "IncludePlannedDeletion")
    limit = number(params, "MaxResults", 1, 100) or 100
    token = string(params, "NextToken", 1, 4096)
    by = _choice(params, "SortBy", SORT_KEYS, "created-date")
    order = _choice(params, "SortOrder", ("asc", "desc"), "asc")
    filters = _filters(params)
    parts: tuple[object, ...] = ("list", planned, by, order, filters)
    ordered = await _ordered(ask, planned, filters, by, order)
    shown, next_token = _window(ask, parts, token, limit, ordered, order == "desc")
    versions = await versions_by_secret(ask.session, [row for _, row in shown])
    body: Body = {
        "SecretList": [
            secret_entry(ask.call, row, visible(versions[row.id], ask.now)) for _, row in shown
        ]
    }
    if next_token is not None:
        body["NextToken"] = next_token
    return body


async def batch_get_secret_value(ask: Ask) -> Body:
    params = ask.params
    ids = strings(params, "SecretIdList", 1, 20, 1, 2048)
    if (ids is None) == (params.get("Filters") is None):
        raise invalid("You must include Filters or SecretIdList, but not both.")
    values: list[Body] = []
    errors: list[Body] = []
    if ids is not None:
        if "NextToken" in params or "MaxResults" in params:
            raise invalid("NextToken and MaxResults apply to Filters, not SecretIdList.")
        for secret_id in ids:
            await _read_one(ask, secret_id, values, errors)
        return {"SecretValues": values, "Errors": errors}
    limit = number(params, "MaxResults", 1, 20) or 20
    token = string(params, "NextToken", 1, 4096)
    filters = _filters(params)
    parts: tuple[object, ...] = ("batch", filters)
    ordered = await _ordered(ask, False, filters, "name", "asc")
    shown, next_token = _window(ask, parts, token, limit, ordered, False)
    for _, row in shown:
        await _read_one(ask, row.name, values, errors, row)
    body: Body = {"SecretValues": values, "Errors": errors}
    if next_token is not None:
        body["NextToken"] = next_token
    return body


async def _read_one(
    ask: Ask,
    secret_id: str,
    values: list[Body],
    errors: list[Body],
    row: CloudSecret | None = None,
) -> None:
    """One secret's current value, or the error for it, as a batch answer holds it."""
    try:
        if row is None:
            row = await secret_named(ask, secret_id)
            live(row)
        version = select_version(await live_versions(ask, row), None, None)
        values.append(value_body(ask, row, version))
    except Refused as refused:
        errors.append(
            {"SecretId": secret_id, "ErrorCode": refused.code, "Message": refused.message}
        )
