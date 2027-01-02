"""Cloud SQL's JSON forms, and the checks on what a caller sends.

A setting we cannot make true on one machine is refused by name, with a plain sentence. A setting
we keep is shown back exactly as it was sent, so a reader never sees a value we did not store.
"""

import hashlib
import json
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.cloud.call import Refused
from app.cloud.sql import google_tiers as tiers
from app.cloud.sql.tables_google import SqlBackup, SqlDatabase, SqlInstance, SqlOperation, SqlUser

HOST = "127.0.0.1"
INSTANCE = re.compile(r"[a-z][a-z0-9-]{0,96}[a-z0-9]")
# Every Postgres version Google names, so a refusal can say it is named but not served.
GOOGLE_POSTGRES = frozenset({"POSTGRES_9_6", *(f"POSTGRES_{n}" for n in range(10, 21))})
SETTINGS = frozenset(
    {
        "kind",
        "settingsVersion",
        "tier",
        "dataDiskSizeGb",
        "databaseFlags",
        "userLabels",
        "deletionProtectionEnabled",
        "backupConfiguration",
        "ipConfiguration",
        "storageAutoResize",
        "availabilityType",
        "activationPolicy",
        "dataDiskType",
    }
)
INSTANCE_FIELDS = frozenset({"name", "region", "databaseVersion", "settings", "kind"})
ACTIVATION_POLICIES = frozenset({"ALWAYS", "NEVER"})
# The cloud's states for our phases. Starting and restoring show as MAINTENANCE.
STATES = {
    "creating": "PENDING_CREATE",
    "starting": "MAINTENANCE",
    "restoring": "MAINTENANCE",
    "running": "RUNNABLE",
    "stopped": "SUSPENDED",
    "failed": "FAILED",
    "deleting": "PENDING_DELETE",
}
BACKUP_STATES = {
    "enqueued": "ENQUEUED",
    "running": "RUNNING",
    "successful": "SUCCESSFUL",
    "failed": "FAILED",
    "deleted": "DELETED",
}
DEFAULT_SETTINGS: dict[str, Any] = {
    "tier": "db-f1-micro",
    "dataDiskSizeGb": 10,
    "databaseFlags": [],
    "userLabels": {},
    "deletionProtectionEnabled": False,
    "backupConfiguration": {"enabled": False},
    "ipConfiguration": {"ipv4Enabled": False},
    "storageAutoResize": False,
    "availabilityType": "ZONAL",
}
LABEL = re.compile(r"[a-z0-9_-]{1,63}")


def rfc3339(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def refuse_unbuilt(what: str) -> Refused:
    return Refused("UNIMPLEMENTED", f"{what} is not built on one machine.", 501)


def instance_name(value: object) -> str:
    if not isinstance(value, str) or not INSTANCE.fullmatch(value):
        raise Refused("INVALID_ARGUMENT", "The instance name is not valid.", 400)
    return value


def region_of(value: object) -> str:
    if not isinstance(value, str) or not tiers.REGION.fullmatch(value):
        raise Refused("INVALID_ARGUMENT", "The region is not valid.", 400)
    return value


def database_version(value: object) -> str:
    # Only text can be a key of the tables; a list or an object is refused as not a version.
    if isinstance(value, str) and value in tiers.POSTGRES_IMAGES:
        return value
    if isinstance(value, str) and value in GOOGLE_POSTGRES:
        raise refuse_unbuilt(f"The version {value}")
    raise Refused("INVALID_ARGUMENT", "This database version is not one Google names.", 400)


def name_of(value: object, what: str) -> str:
    """A database or user name: a Postgres identifier, not owned by the server."""
    if not isinstance(value, str) or not tiers.NAME.fullmatch(value):
        raise Refused("INVALID_ARGUMENT", f"The {what} name is not valid.", 400)
    if value.startswith(tiers.RESERVED_PREFIX):
        raise Refused("INVALID_ARGUMENT", "Names that start with pg_ belong to the server.", 400)
    return value


def password_of(value: object) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= tiers.MAX_PASSWORD:
        raise Refused("INVALID_ARGUMENT", "The password must have 1 to 128 characters.", 400)
    return value


def parse_settings(data: Mapping[str, Any], base: Mapping[str, Any], cap_gb: int) -> dict[str, Any]:
    """The settings after a change: the base, with the sent values checked and set on top."""
    for key in data:
        if key not in SETTINGS:
            raise Refused("INVALID_ARGUMENT", f"Unknown setting {key!r}.", 400)
    out = dict(base)
    if "tier" in data:
        out["tier"] = _tier(data["tier"])
    if "dataDiskSizeGb" in data:
        out["dataDiskSizeGb"] = _disk(data["dataDiskSizeGb"], cap_gb)
    if "databaseFlags" in data:
        out["databaseFlags"] = _flags(data["databaseFlags"])
    if "userLabels" in data:
        out["userLabels"] = _labels(data["userLabels"])
    if "deletionProtectionEnabled" in data:
        out["deletionProtectionEnabled"] = _flag(
            data["deletionProtectionEnabled"], "deletion protection"
        )
    if "backupConfiguration" in data:
        _only_disabled_backups(data["backupConfiguration"])
        out["backupConfiguration"] = {"enabled": False}
    if "ipConfiguration" in data:
        _only_local_ip(data["ipConfiguration"])
        out["ipConfiguration"] = {"ipv4Enabled": False}
    if "storageAutoResize" in data and data["storageAutoResize"] is not False:
        raise refuse_unbuilt("Storage auto resize")
    if "availabilityType" in data and data["availabilityType"] != "ZONAL":
        raise refuse_unbuilt("Regional availability, which needs a second machine")
    if "dataDiskType" in data:
        raise refuse_unbuilt("A choice of data disk type")
    if "activationPolicy" in data:
        out["activationPolicy"] = _policy(data["activationPolicy"])
    return out


def _policy(value: object) -> str:
    if isinstance(value, str) and value in ACTIVATION_POLICIES:
        return value
    raise Refused("INVALID_ARGUMENT", "The activation policy is ALWAYS or NEVER.", 400)


def _tier(value: object) -> str:
    if isinstance(value, str) and value in tiers.TIERS:
        return value
    names = ", ".join(sorted(tiers.TIERS))
    raise Refused("INVALID_ARGUMENT", f"This tier is not served here. Served: {names}.", 400)


def _disk(value: object, cap_gb: int) -> int:
    try:
        size = int(value)  # type: ignore[call-overload]
    except (TypeError, ValueError):
        raise Refused("INVALID_ARGUMENT", "dataDiskSizeGb must be a whole number.", 400) from None
    if not 10 <= size <= cap_gb:
        raise Refused("INVALID_ARGUMENT", f"dataDiskSizeGb must be from 10 to {cap_gb}.", 400)
    return size


def _flag(value: object, what: str) -> bool:
    if not isinstance(value, bool):
        raise Refused("INVALID_ARGUMENT", f"The {what} setting must be true or false.", 400)
    return value


def _flags(value: object) -> list[dict[str, str]]:
    if not isinstance(value, list):
        raise Refused("INVALID_ARGUMENT", "databaseFlags must be a list.", 400)
    out: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in value:
        if not isinstance(item, dict) or set(item) - {"name", "value"}:
            raise Refused("INVALID_ARGUMENT", "Each database flag has a name and a value.", 400)
        name, raw = item.get("name"), item.get("value")
        if not isinstance(name, str) or name not in tiers.FLAGS or name in seen:
            served = ", ".join(sorted(tiers.FLAGS))
            message = f"This flag is not served here. Served: {served}."
            raise Refused("INVALID_ARGUMENT", message, 400)
        seen.add(str(name))
        out.append({"name": str(name), "value": _flag_value(tiers.FLAGS[str(name)], raw)})
    return out


def _flag_value(flag: tiers.Flag, raw: object) -> str:
    if flag.kind == "STRING":
        if raw in flag.choices:
            return str(raw)
        raise Refused("INVALID_ARGUMENT", f"{flag.name} takes one of {list(flag.choices)}.", 400)
    text = str(raw)
    if not re.fullmatch(r"-?\d{1,10}", text) or not flag.low <= int(text) <= flag.high:
        raise Refused("INVALID_ARGUMENT", f"{flag.name} is out of range.", 400)
    return text


def _labels(value: object) -> dict[str, str]:
    if not isinstance(value, dict) or len(value) > 64:
        raise Refused("INVALID_ARGUMENT", "userLabels must be a map of up to 64 labels.", 400)
    for key, label in value.items():
        if not LABEL.fullmatch(str(key)) or not isinstance(label, str) or len(label) > 63:
            raise Refused("INVALID_ARGUMENT", "A label name or value is not valid.", 400)
    return {str(key): str(label) for key, label in value.items()}


def _only_disabled_backups(value: object) -> None:
    if not isinstance(value, dict) or set(value) - {"enabled", "kind"}:
        raise refuse_unbuilt("Backup settings other than enabled")
    if value.get("enabled", False) is not False:
        raise refuse_unbuilt("Automatic backups; use the backupRuns insert call")


def _only_local_ip(value: object) -> None:
    if not isinstance(value, dict) or set(value) - {"ipv4Enabled", "kind"}:
        raise refuse_unbuilt("This IP configuration")
    if value.get("ipv4Enabled", False) is not False:
        raise refuse_unbuilt("A public address; the instance listens on 127.0.0.1 only")


def instance_json(row: SqlInstance) -> dict[str, Any]:
    settings = settings_json(row)
    return {
        "kind": "sql#instance",
        "name": row.name,
        "project": row.project,
        "region": row.region,
        "databaseVersion": row.version,
        "state": STATES[row.phase],
        "instanceType": "CLOUD_SQL_INSTANCE",
        "backendType": "SECOND_GEN",
        "connectionName": f"{row.project}:{row.region}:{row.name}",
        "ipAddresses": [{"type": "PRIMARY", "ipAddress": HOST}],
        "settings": settings,
        "etag": hashlib.sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest(),
        "createTime": rfc3339(row.created_at),
    }


def settings_json(row: SqlInstance) -> dict[str, Any]:
    stored = row.settings
    return {
        "kind": "sql#settings",
        "tier": stored["tier"],
        "dataDiskSizeGb": str(stored["dataDiskSizeGb"]),
        "databaseFlags": stored.get("databaseFlags", []),
        "userLabels": stored.get("userLabels", {}),
        "deletionProtectionEnabled": stored.get("deletionProtectionEnabled", False),
        "backupConfiguration": {"kind": "sql#backupConfiguration", "enabled": False},
        "ipConfiguration": {"kind": "sql#ipConfiguration", "ipv4Enabled": False},
        "storageAutoResize": False,
        "availabilityType": "ZONAL",
        "activationPolicy": stored.get("activationPolicy", "ALWAYS"),
    }


def operation_json(op: SqlOperation) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "sql#operation",
        "name": op.id,
        "operationType": op.op_type,
        "status": op.status,
        "user": "local",
        "insertTime": rfc3339(op.created_at),
        "targetId": op.target,
        "targetProject": op.project,
    }
    if op.ended_at is not None:
        out["endTime"] = rfc3339(op.ended_at)
    if op.error:
        out["error"] = {"kind": "sql#operationError", "code": "INTERNAL", "message": op.error}
    return out


def user_json(row: SqlInstance, user: SqlUser) -> dict[str, Any]:
    return {
        "kind": "sql#user",
        "name": user.name,
        "instance": row.name,
        "project": row.project,
        "host": "",
        "type": "BUILT_IN",
    }


def database_json(row: SqlInstance, database: SqlDatabase) -> dict[str, Any]:
    out: dict[str, Any] = {
        "kind": "sql#database",
        "name": database.name,
        "instance": row.name,
        "project": row.project,
        "charset": database.charset,
    }
    if database.collation:
        out["collation"] = database.collation
    return out


def backup_json(row: SqlInstance, run: SqlBackup) -> dict[str, Any]:
    return {
        "kind": "sql#backupRun",
        "id": str(run.id),
        "instance": row.name,
        "status": BACKUP_STATES[run.status],
        "type": run.kind,
        "description": run.description,
        "enqueuedTime": rfc3339(run.created_at),
        "startTime": rfc3339(run.started_at),
        "endTime": rfc3339(run.ended_at),
    }


def connect_json(row: SqlInstance) -> dict[str, Any]:
    return {
        "kind": "sql#connectSettings",
        "region": row.region,
        "databaseVersion": row.version,
        "backendType": "SECOND_GEN",
        "connectionName": f"{row.project}:{row.region}:{row.name}",
        "ipAddresses": [{"type": "PRIMARY", "ipAddress": HOST}],
        "pscEnabled": False,
    }


def tier_json(name: str) -> dict[str, Any]:
    size = tiers.TIERS[name]
    return {
        "kind": "sql#tier",
        "tier": name,
        "RAM": str(size.memory_mb * 1024 * 1024),
        "DiskQuota": str(1024 * 1024 * 1024 * 1024),
        "region": [],
    }


def flag_json(name: str) -> dict[str, Any]:
    flag = tiers.FLAGS[name]
    out: dict[str, Any] = {
        "kind": "sql#flag",
        "name": flag.name,
        "type": "INTEGER" if flag.kind == "INTEGER" else "STRING",
        "appliesTo": list(tiers.POSTGRES_SERVED),
        "requiresRestart": True,
        "inBeta": False,
    }
    if flag.kind == "INTEGER":
        out["minValue"] = str(flag.low)
        out["maxValue"] = str(flag.high)
    else:
        out["allowedStringValues"] = list(flag.choices)
    return out
