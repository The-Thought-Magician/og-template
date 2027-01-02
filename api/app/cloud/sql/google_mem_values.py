"""Memorystore's JSON forms and the checks on an instance body, for our Valkey instances.

Only Valkey runs here. A Memorystore for Redis field is refused by name, because a Redis client
would otherwise get Valkey answers without knowing it.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from app.cloud.call import Refused
from app.cloud.sql import google_tiers as tiers
from app.cloud.sql.tables_google import SqlInstance, SqlOperation

HOST = "127.0.0.1"
INSTANCE_ID = re.compile(r"[a-z][a-z0-9-]{0,61}[a-z0-9]")
BODY_FIELDS = frozenset(
    {
        "name",
        "labels",
        "engineVersion",
        "engineConfigs",
        "nodeType",
        "shardCount",
        "replicaCount",
        "mode",
        "authorizationMode",
        "transitEncryptionMode",
        "deletionProtectionEnabled",
    }
)
REDIS_FIELDS = frozenset(
    {
        "redisVersion",
        "tier",
        "memorySizeGb",
        "authorizedNetwork",
        "redisConfigs",
        "readReplicasMode",
    }
)
UPDATABLE = frozenset({"labels", "engineConfigs", "nodeType", "deletionProtectionEnabled"})
STATES = {"creating": "CREATING", "running": "ACTIVE", "starting": "CREATING"}
DEFAULT_ENGINE = "VALKEY_8_0"
DEFAULT_NODE = "SHARED_CORE_NANO"
VERB_TYPE = "type.googleapis.com/google.cloud.memorystore.v1.OperationMetadata"
EMPTY_TYPE = {"@type": "type.googleapis.com/google.protobuf.Empty"}


def rfc3339(moment: datetime | None) -> str | None:
    if moment is None:
        return None
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def unbuilt(what: str) -> Refused:
    return Refused("UNIMPLEMENTED", f"{what} is not built on one machine.", 501)


def instance_id(value: object) -> str:
    if not isinstance(value, str) or not INSTANCE_ID.fullmatch(value):
        raise Refused("INVALID_ARGUMENT", "The instance ID is not valid.", 400)
    return value


def check_fields(body: Mapping[str, Any], allowed: frozenset[str]) -> None:
    """Refuses a Redis field by name, and any other field the instance does not have."""
    for key in body:
        if key in REDIS_FIELDS:
            raise Refused(
                "INVALID_ARGUMENT",
                f"{key} is a Memorystore for Redis field. This server runs Valkey only.",
                400,
            )
        if key not in allowed:
            raise Refused("INVALID_ARGUMENT", f"Unknown field {key!r}.", 400)


def engine_of(value: object) -> str:
    if value is None:
        return DEFAULT_ENGINE
    if isinstance(value, str) and value in tiers.VALKEY_IMAGES:
        return value
    raise Refused("INVALID_ARGUMENT", "This engine version is not one this server runs.", 400)


def node_of(value: object) -> str:
    if value is None:
        return DEFAULT_NODE
    if isinstance(value, str) and value in tiers.NODE_TYPES:
        return value
    served = ", ".join(sorted(tiers.NODE_TYPES))
    raise Refused("INVALID_ARGUMENT", f"This node type is not served. Served: {served}.", 400)


def config_of(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise Refused("INVALID_ARGUMENT", "engineConfigs must be a map.", 400)
    out: dict[str, str] = {}
    for key, raw in value.items():
        flag = tiers.VALKEY_CONFIGS.get(str(key))
        if flag is None:
            raise Refused("INVALID_ARGUMENT", f"The config {key!r} is not served here.", 400)
        text = str(raw)
        if flag.kind == "STRING" and text not in flag.choices:
            raise Refused("INVALID_ARGUMENT", f"{key} takes one of {list(flag.choices)}.", 400)
        if flag.kind == "INTEGER" and not (text.isdigit() and flag.low <= int(text) <= flag.high):
            raise Refused("INVALID_ARGUMENT", f"{key} is out of range.", 400)
        out[str(key)] = text
    return out


def labels_of(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > 64:
        raise Refused("INVALID_ARGUMENT", "labels must be a map of up to 64 labels.", 400)
    return {str(key): str(label) for key, label in value.items()}


def settings_of(body: Mapping[str, Any], base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """The instance's settings from a body. Fields not sent keep the base's value, or a default."""
    base = dict(base or {})
    # One shard is the standalone instance; a replica is a second node, which is not built.
    if body.get("shardCount") not in (0, 1, None):
        raise unbuilt("Sharding")
    if body.get("replicaCount") not in (0, None):
        raise unbuilt("Replicas")
    if body.get("mode", "STANDALONE") != "STANDALONE":
        raise unbuilt("Cluster mode")
    if body.get("authorizationMode", "AUTH_DISABLED") != "AUTH_DISABLED":
        raise unbuilt("IAM and token authorization")
    transit = body.get("transitEncryptionMode", "TRANSIT_ENCRYPTION_DISABLED")
    if transit != "TRANSIT_ENCRYPTION_DISABLED":
        raise unbuilt("Transit encryption")
    settings: dict[str, Any] = {
        "nodeType": base.get("nodeType", DEFAULT_NODE),
        "engineConfigs": base.get("engineConfigs", {}),
        "labels": base.get("labels", {}),
        "deletionProtectionEnabled": base.get("deletionProtectionEnabled", False),
    }
    if "nodeType" in body:
        settings["nodeType"] = node_of(body["nodeType"])
    if "engineConfigs" in body:
        settings["engineConfigs"] = config_of(body["engineConfigs"])
    if "labels" in body:
        settings["labels"] = labels_of(body["labels"])
    if "deletionProtectionEnabled" in body:
        protection = body["deletionProtectionEnabled"]
        if not isinstance(protection, bool):
            raise Refused("INVALID_ARGUMENT", "deletionProtectionEnabled must be a boolean.", 400)
        settings["deletionProtectionEnabled"] = protection
    return settings


def instance_json(row: SqlInstance) -> dict[str, Any]:
    name = f"projects/{row.project}/locations/{row.region}/instances/{row.name}"
    stored = row.settings
    return {
        "name": name,
        "createTime": rfc3339(row.created_at),
        "updateTime": rfc3339(row.updated_at),
        "labels": stored.get("labels", {}),
        "state": STATES.get(row.phase, "ACTIVE"),
        "uid": row.id,
        "replicaCount": 0,
        "shardCount": 1,
        "nodeType": stored["nodeType"],
        "engineVersion": row.version,
        "engineConfigs": stored.get("engineConfigs", {}),
        "mode": "STANDALONE",
        "authorizationMode": "AUTH_DISABLED",
        "transitEncryptionMode": "TRANSIT_ENCRYPTION_DISABLED",
        "deletionProtectionEnabled": stored.get("deletionProtectionEnabled", False),
        "discoveryEndpoints": [{"address": HOST, "port": row.host_port or 0, "network": "local"}],
    }


def operation_json(
    row: SqlInstance, verb: str, response: dict[str, Any] | None, op_id: str
) -> dict[str, Any]:
    """Memorystore answers a change with an operation that is already done, and keeps it so the
    caller can read it back by its name (see operation_view). Nothing is left to poll."""
    name = f"projects/{row.project}/locations/{row.region}/instances/{row.name}"
    out: dict[str, Any] = {
        "name": operation_name(row.project, row.region, op_id),
        "metadata": {
            "@type": VERB_TYPE,
            "createTime": rfc3339(datetime.now(UTC)),
            "endTime": rfc3339(datetime.now(UTC)),
            "target": name,
            "verb": verb,
            "statusMessage": "",
            "requestedCancellation": False,
            "apiVersion": "v1",
        },
        "done": True,
    }
    if response is None:
        out["response"] = dict(EMPTY_TYPE)
    else:
        out["response"] = {
            "@type": "type.googleapis.com/google.cloud.memorystore.v1.Instance",
            **response,
        }
    return out


def operation_name(project: str, location: str, op_id: str) -> str:
    """The name Google gives an operation: operation- and the id, which is 32 hex digits here."""
    return f"projects/{project}/locations/{location}/operations/operation-{op_id}"


def operation_view(op: SqlOperation) -> dict[str, Any]:
    """An operation read back by its name. The response is not kept; read the instance for it."""
    out: dict[str, Any] = {
        "name": operation_name(op.project, op.region, op.id),
        "metadata": {
            "@type": VERB_TYPE,
            "createTime": rfc3339(op.created_at),
            "endTime": rfc3339(op.ended_at),
            "target": op.target,
            "verb": op.op_type,
            "statusMessage": "",
            "requestedCancellation": False,
            "apiVersion": "v1",
        },
        "done": op.status == "DONE",
    }
    if op.error:
        out["error"] = {"code": 13, "message": op.error}
    return out
