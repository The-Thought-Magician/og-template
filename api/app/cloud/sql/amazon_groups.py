"""Parameter groups and engine versions, for RDS and for ElastiCache, with one set of functions.

The two clouds name the same things differently (DBParameterGroup and CacheParameterGroup, and
`Parameters` and `ParameterNameValues`), so `NAMES` holds the names of each and the functions
read and write through it.

A group's settings are applied when an instance next starts, because that is how a container
takes them. So a modify that asks for `immediate` is refused with that plain sentence.
"""

from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.sql.amazon_common import Ask, may_use, page
from app.cloud.sql.amazon_engines import (
    ENGINES,
    POSTGRES_SETTINGS,
    VALKEY_SETTINGS,
    VALKEY_WORDS,
    check_name,
    family_ok,
    setting,
)
from app.cloud.sql.amazon_xml import Many
from app.cloud.sql.tables_sql_amazon import CloudSqlInstance, CloudSqlParameterGroup


@dataclass(frozen=True)
class Names:
    kind: str
    key: str
    family: str
    wrapper: str
    member: str
    missing: str
    exists: str
    in_use: str
    changes: str
    engine: str
    versions_wrapper: str
    versions_member: str
    family_field: str
    engine_name: str


NAMES: dict[str, Names] = {
    "rds": Names(
        kind="rds",
        key="DBParameterGroupName",
        family="DBParameterGroupFamily",
        wrapper="DBParameterGroups",
        member="DBParameterGroup",
        missing="DBParameterGroupNotFound",
        exists="DBParameterGroupAlreadyExists",
        in_use="InvalidDBParameterGroupState",
        changes="Parameters",
        engine="postgres",
        versions_wrapper="DBEngineVersions",
        versions_member="DBEngineVersion",
        family_field="DBParameterGroupFamily",
        engine_name="postgres",
    ),
    "elasticache": Names(
        kind="elasticache",
        key="CacheParameterGroupName",
        family="CacheParameterGroupFamily",
        wrapper="CacheParameterGroups",
        member="CacheParameterGroup",
        missing="CacheParameterGroupNotFound",
        exists="CacheParameterGroupAlreadyExists",
        in_use="InvalidCacheParameterGroupState",
        changes="ParameterNameValues",
        engine="valkey",
        versions_wrapper="CacheEngineVersions",
        versions_member="CacheEngineVersion",
        family_field="CacheParameterGroupFamily",
        engine_name="valkey",
    ),
}


def _names(kind: str) -> Names:
    return NAMES[kind]


def view(ask: Ask, names: Names, row: CloudSqlParameterGroup) -> dict[str, Any]:
    return {
        names.key: row.name,
        names.family: row.family,
        "Description": row.description,
        "DBParameterGroupArn" if names.kind == "rds" else "ARN": ask.arn(
            "pg" if names.kind == "rds" else "parametergroup", row.name
        ),
    }


async def _group(ask: Ask, names: Names, name: str, lock: bool = False) -> CloudSqlParameterGroup:
    """The group with this name. A writer locks the row, so two changes of one group run in turn."""
    statement = select(CloudSqlParameterGroup).where(
        CloudSqlParameterGroup.kind == names.kind, CloudSqlParameterGroup.name == name
    )
    if lock:
        statement = statement.with_for_update()
    row = await ask.session.scalar(statement)
    if row is None or not may_use(ask, name):
        raise Refused(names.missing, f"{names.member} {name} not found.", 404)
    return row


async def _visible(ask: Ask, names: Names) -> list[CloudSqlParameterGroup]:
    prefix = ask.caller.sql_prefix
    if prefix is None:
        return []
    rows = await ask.session.scalars(
        select(CloudSqlParameterGroup)
        .where(
            CloudSqlParameterGroup.kind == names.kind,
            CloudSqlParameterGroup.name.startswith(prefix),
        )
        .order_by(CloudSqlParameterGroup.name)
    )
    return list(rows)


async def create_group(ask: Ask, kind: str) -> dict[str, Any]:
    names = _names(kind)
    p = ask.params
    p.reject({names.key, names.family, "Description", "Tags"}, {})
    name = check_name(p.text(names.key, required=True) or "", "InvalidParameterValue")
    if not may_use(ask, name):
        raise Refused("AccessDenied", "This key may not use that name.", 403)
    family = p.text(names.family, required=True) or ""
    family_ok(kind, family)
    description = p.text("Description", required=True, high=255) or ""
    taken = await ask.session.scalar(
        select(CloudSqlParameterGroup.id).where(
            CloudSqlParameterGroup.kind == kind, CloudSqlParameterGroup.name == name
        )
    )
    if taken is not None:
        raise Refused(names.exists, f"{names.member} {name} already exists.", 400)
    row = CloudSqlParameterGroup(
        kind=kind,
        name=name,
        family=family,
        description=description,
        parameters={},
        tags=p.tags(),
        created_at=ask.now,
    )
    ask.session.add(row)
    await ask.session.flush()
    return {names.member: view(ask, names, row)}


async def describe_groups(ask: Ask, kind: str) -> dict[str, Any]:
    names = _names(kind)
    p = ask.params
    p.reject({names.key, "MaxRecords", "Marker"}, {"Filters": "filters are not run here."})
    name = p.text(names.key)
    rows = [await _group(ask, names, name)] if name else await _visible(ask, names)
    chunk, marker = page(rows, lambda row: row.name, p)
    return {
        names.wrapper: Many(names.wrapper, names.member, [view(ask, names, r) for r in chunk]),
        "Marker": marker,
    }


def _catalogue(kind: str) -> dict[str, tuple[str, str]]:
    """Each setting this server takes, with its type and its allowed values."""
    if kind == "rds":
        return {
            name: ("integer", f"{low}-{high}") for name, (low, high) in POSTGRES_SETTINGS.items()
        }
    found: dict[str, tuple[str, str]] = {
        name: ("integer", f"{low}-{high}") for name, (low, high) in VALKEY_SETTINGS.items()
    }
    for name, words in VALKEY_WORDS.items():
        found[name] = ("string", ",".join(sorted(words)))
    return found


async def describe_parameters(ask: Ask, kind: str) -> dict[str, Any]:
    names = _names(kind)
    p = ask.params
    p.reject(
        {names.key, "Source", "MaxRecords", "Marker"}, {"Filters": "filters are not run here."}
    )
    row = await _group(ask, names, p.text(names.key, required=True) or "")
    wanted = p.text("Source")
    items: list[dict[str, Any]] = []
    for name, (datatype, allowed) in sorted(_catalogue(kind).items()):
        value = row.parameters.get(name)
        if wanted == "user" and value is None:
            continue
        if wanted == "engine-default" and value is not None:
            continue
        items.append(
            {
                "ParameterName": name,
                "ParameterValue": value,
                "Description": f"A setting this server allows: {name}.",
                "Source": "user" if value is not None else "engine-default",
                "DataType": datatype,
                "AllowedValues": allowed,
                "IsModifiable": True,
            }
        )
    chunk, marker = page(items, lambda item: item["ParameterName"], p)
    return {"Parameters": Many("Parameters", "Parameter", chunk), "Marker": marker}


def _changes(ask: Ask, kind: str, names: Names) -> dict[str, str]:
    """The name and value pairs of a modify, each checked against the allowlist."""
    changes: dict[str, str] = {}
    for item in ask.params.items(names.changes):
        if set(item) - {"ParameterName", "ParameterValue", "ApplyMethod"}:
            raise Refused(
                "InvalidParameterValue", "A parameter has a field this server lacks.", 400
            )
        name = item.get("ParameterName", "")
        value = item.get("ParameterValue")
        if value is None:
            raise Refused("InvalidParameterValue", f"{name} needs a ParameterValue.", 400)
        if item.get("ApplyMethod") == "immediate":
            raise Refused(
                "UnsupportedOperation",
                f"{name}: this server applies settings when an instance next starts, so "
                "`immediate` is not run here.",
                400,
            )
        changes[name] = setting(kind, name, value)
    return changes


async def modify_group(ask: Ask, kind: str) -> dict[str, Any]:
    names = _names(kind)
    p = ask.params
    p.reject({names.key, names.changes}, {})
    row = await _group(ask, names, p.text(names.key, required=True) or "", lock=True)
    if not p.has(names.changes):
        raise Refused("MissingParameter", f"The request must contain {names.changes}.", 400)
    row.parameters = dict(row.parameters) | _changes(ask, kind, names)
    return {names.key: row.name}


async def reset_group(ask: Ask, kind: str) -> dict[str, Any]:
    names = _names(kind)
    p = ask.params
    p.reject({names.key, "ResetAllParameters", names.changes}, {})
    row = await _group(ask, names, p.text(names.key, required=True) or "", lock=True)
    if p.flag("ResetAllParameters"):
        row.parameters = {}
    else:
        # A new dict, not an in-place pop: the database takes a JSON column only on assignment.
        reset = {item.get("ParameterName", "") for item in p.items(names.changes)}
        row.parameters = {key: value for key, value in row.parameters.items() if key not in reset}
    return {names.key: row.name}


async def delete_group(ask: Ask, kind: str) -> None:
    names = _names(kind)
    p = ask.params
    p.reject({names.key}, {})
    row = await _group(ask, names, p.text(names.key, required=True) or "", lock=True)
    used = await ask.session.scalar(
        select(CloudSqlInstance.id).where(
            CloudSqlInstance.kind == kind, CloudSqlInstance.parameter_group == row.name
        )
    )
    if used is not None:
        raise Refused(names.in_use, f"{names.member} {row.name} is in use by an instance.", 400)
    await ask.session.delete(row)


async def engine_versions(ask: Ask, kind: str) -> dict[str, Any]:
    names = _names(kind)
    p = ask.params
    p.reject(
        {"Engine", "EngineVersion", names.family, "DefaultOnly", "MaxRecords", "Marker"},
        {"Filters": "filters are not run here."},
    )
    engine = p.text("Engine")
    if engine is not None and engine != names.engine_name:
        return {
            names.versions_wrapper: Many(names.versions_wrapper, names.versions_member, []),
            "Marker": None,
        }
    wanted = p.text("EngineVersion")
    wanted_family = p.text(names.family)
    default_only = p.flag("DefaultOnly")
    engine_spec = ENGINES[kind][names.engine]
    items: list[dict[str, Any]] = []
    for version in sorted(engine_spec.versions):
        if wanted not in (None, version):
            continue
        if default_only and version != engine_spec.default_version:
            continue
        # The family is the engine and its major version, such as postgres17 or valkey8.
        family = f"{names.engine_name}{version.split('.')[0]}"
        if wanted_family not in (None, family):
            continue
        items.append(
            {
                "Engine": names.engine_name,
                "EngineVersion": version,
                names.family_field: family,
                "DBEngineDescription"
                if kind == "rds"
                else "CacheEngineDescription": f"{names.engine_name} on this server",
                "DBEngineVersionDescription"
                if kind == "rds"
                else "CacheEngineVersionDescription": f"{names.engine_name} {version}",
            }
        )
    chunk, marker = page(items, lambda item: item["EngineVersion"], p)
    return {
        names.versions_wrapper: Many(names.versions_wrapper, names.versions_member, chunk),
        "Marker": marker,
    }
