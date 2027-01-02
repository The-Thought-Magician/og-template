"""The shapes of a table's request: names, key schemas, indexes, projections, throughput, the
stream, tags and the settings a table takes. Each check refuses a wrong value in DynamoDB's own
error shape, before anything is written. The operations are in amazon_tables.py."""

import re
from typing import Any

from app.cloud.data.amazon_common import bool_param, list_param, object_param, text_param
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.amazon_refused import refuse

TABLE_NAME = re.compile(r"[a-zA-Z0-9_.-]+")
ATTRIBUTE_TYPES = ("S", "N", "B")
PROJECTIONS = ("ALL", "KEYS_ONLY", "INCLUDE")
STREAM_VIEWS = ("NEW_IMAGE", "OLD_IMAGE", "NEW_AND_OLD_IMAGES", "KEYS_ONLY")
TABLE_CLASSES = ("STANDARD", "STANDARD_INFREQUENT_ACCESS")
# Limits on indexes per table. Not confirmed against the fetched docs; the refusal names them.
MAX_GLOBAL_INDEXES = 20
MAX_LOCAL_INDEXES = 5
MAX_INDEX_ATTRIBUTES = 20


def _attribute_names(entries: list[Any]) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise invalid("Invalid AttributeDefinitions")
        name = text_param(entry, "AttributeName", required=True, low=1, high=255)
        kind = entry.get("AttributeType")
        if kind not in ATTRIBUTE_TYPES:
            raise invalid(
                "1 validation error detected: Value at 'AttributeType' failed to "
                "satisfy constraint: Member must satisfy enum value set: [B, N, S]"
            )
        found.append((name or "", kind))
    names = [name for name, _ in found]
    if len(set(names)) != len(names):
        raise invalid("Collection contains duplicate attribute names")
    return found


def _key_schema(entries: Any, local: bool = False) -> list[dict[str, str]]:
    if not isinstance(entries, list) or not 1 <= len(entries) <= 2:
        raise invalid("Invalid KeySchema: the key schema must have one or two elements")
    schema: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            raise invalid("Invalid KeySchema")
        name = text_param(entry, "AttributeName", required=True, low=1, high=255) or ""
        kind = entry.get("KeyType")
        if kind not in ("HASH", "RANGE"):
            raise invalid(
                "1 validation error detected: Value at 'KeyType' failed to satisfy "
                "constraint: Member must satisfy enum value set: [HASH, RANGE]"
            )
        schema.append({"AttributeName": name, "KeyType": kind})
    if schema[0]["KeyType"] != "HASH" or (len(schema) == 2 and schema[1]["KeyType"] != "RANGE"):
        raise invalid("Invalid KeySchema: the HASH key must come first, then an optional RANGE")
    if local and len(schema) != 2:
        raise invalid(
            "One or more parameter values were invalid: Local Secondary Index must have a RANGE key"
        )
    return schema


def _projection(value: Any, index_name: str) -> dict[str, Any]:
    projection = object_param({"P": value}, "P") or {"ProjectionType": "KEYS_ONLY"}
    kind = projection.get("ProjectionType", "KEYS_ONLY")
    if kind not in PROJECTIONS:
        raise invalid(f"Unknown ProjectionType for index {index_name}")
    if kind == "INCLUDE":
        attributes = (
            list_param(projection, "NonKeyAttributes", 1, MAX_INDEX_ATTRIBUTES, required=True) or []
        )
        return {"ProjectionType": kind, "NonKeyAttributes": [str(a) for a in attributes]}
    if projection.get("NonKeyAttributes"):
        raise invalid("NonKeyAttributes must be empty unless the projection is INCLUDE")
    return {"ProjectionType": kind}


def _throughput(value: Any, name: str) -> dict[str, int]:
    throughput = object_param({"P": value}, "P")
    if throughput is None:
        return {}
    read = throughput.get("ReadCapacityUnits")
    write = throughput.get("WriteCapacityUnits")
    if not (isinstance(read, int) and isinstance(write, int) and read >= 1 and write >= 1):
        raise invalid(
            f"One or more parameter values were invalid: {name} capacity must be at least 1"
        )
    return {"ReadCapacityUnits": read, "WriteCapacityUnits": write}


def _indexes(items: Any, kind: str, table_hash: str, limit: int) -> list[dict[str, Any]]:
    if items is None:
        return []
    if not isinstance(items, list) or len(items) > limit:
        raise invalid(f"One or more parameter values were invalid: Too many {kind} indexes")
    found: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            raise invalid(f"Invalid {kind} index")
        name = (
            text_param(item, "IndexName", required=True, low=3, high=255, pattern=TABLE_NAME) or ""
        )
        schema = _key_schema(item.get("KeySchema"), local=(kind == "Local"))
        if kind == "Local" and schema[0]["AttributeName"] != table_hash:
            raise invalid(
                "One or more parameter values were invalid: Index KeySchema does not "
                "have the same HASH key as the table"
            )
        entry: dict[str, Any] = {
            "IndexName": name,
            "KeySchema": schema,
            "Projection": _projection(item.get("Projection"), name),
        }
        if kind == "Global":
            entry["ProvisionedThroughput"] = _throughput(item.get("ProvisionedThroughput"), "Index")
        found.append(entry)
    if len({e["IndexName"] for e in found}) != len(found):
        raise invalid("Duplicate index name")
    return found


def _sse(value: Any) -> dict[str, Any] | None:
    spec = object_param({"P": value}, "P")
    if spec is None:
        return None
    if spec.get("SSEType") == "KMS" or spec.get("KMSMasterKeyId") is not None:
        refuse("kms_keys")
    enabled = bool_param(spec, "Enabled") or False
    return {"Status": "ENABLED" if enabled else "DISABLED", "SSEType": "AES256"}


def _stream(value: Any) -> tuple[bool, str | None]:
    spec = object_param({"P": value}, "P")
    if spec is None:
        return False, None
    enabled = bool_param(spec, "StreamEnabled")
    if enabled is None:
        raise invalid("StreamEnabled is required in StreamSpecification")
    view = spec.get("StreamViewType")
    if enabled and view not in STREAM_VIEWS:
        raise invalid("StreamViewType is required when StreamEnabled is true")
    return enabled, view if enabled else None


def _tags(value: Any) -> dict[str, str]:
    tags = list_param({"T": value}, "T", 0, 50) or []
    found: dict[str, str] = {}
    for tag in tags:
        key = text_param(tag, "Key", required=True, low=1, high=128) or ""
        found[key] = text_param(tag, "Value", required=True, low=0, high=256) or ""
    return found


def _refuse_extras(params: dict[str, Any]) -> None:
    for name in (
        "GlobalTableSourceArn",
        "VectorIndexes",
        "ReplicaUpdates",
        "GlobalTableWitnessUpdates",
        "MultiRegionConsistency",
        "GlobalTableSettingsReplicationMode",
        "DisassociationProtectionEnabled",
        "VectorIndexUpdates",
        "VectorIndexOverride",
        "WarmThroughputOverride",
    ):
        if params.get(name) is not None:
            refuse(_REFUSE_KEYS.get(name, "replicas"))


_REFUSE_KEYS = {
    "VectorIndexes": "vectors",
    "VectorIndexUpdates": "vectors",
    "VectorIndexOverride": "vectors",
    "WarmThroughputOverride": "warm",
}


def _check_keys(
    definitions: list[tuple[str, str]],
    table_schema: list[dict[str, str]],
    indexes: list[dict[str, Any]],
) -> None:
    used = {entry["AttributeName"] for entry in table_schema}
    for index in indexes:
        used |= {entry["AttributeName"] for entry in index["KeySchema"]}
    defined = {name for name, _ in definitions}
    if used != defined:
        raise invalid(
            "Number of attributes in key schema must match number of attributes "
            "defined in attribute definitions"
        )
