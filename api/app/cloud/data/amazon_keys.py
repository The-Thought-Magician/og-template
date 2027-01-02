"""Keys of a table: reading a key from a request, from a stored item, and the index entries an item
makes. A key holds exactly the table's key attributes, each of its declared type, and the sizes
are checked (2048 bytes for a partition key, 1024 for a sort key)."""

from dataclasses import dataclass
from typing import Any

from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.tables_amazon import DynamoIndex, DynamoTable

Value = dict[str, Any]
Item = dict[str, Value]


@dataclass(frozen=True)
class KeyParts:
    """A key as the database holds it: the partition key as text, and the sort key as its text
    and its typed columns. `rk` is None for a table whose key is the partition key alone."""

    hk: Value
    rk: Value | None
    hk_text: str
    rk_key: str
    rk_cols: dict[str, Any]

    def attrs(self, names: tuple[str, str | None]) -> Item:
        out: Item = {names[0]: self.hk}
        if names[1] is not None and self.rk is not None:
            out[names[1]] = self.rk
        return out


def _schema(entries: list[dict[str, Any]]) -> tuple[str, str | None]:
    # Every schema was checked at creation to hold a HASH key, first.
    hash_name = next(e["AttributeName"] for e in entries if e["KeyType"] == "HASH")
    range_name = next((e["AttributeName"] for e in entries if e["KeyType"] == "RANGE"), None)
    return hash_name, range_name


def key_names(table: DynamoTable) -> tuple[str, str | None]:
    return _schema(table.key_schema)


def attribute_types(entries: list[dict[str, Any]]) -> dict[str, str]:
    return {e["AttributeName"]: e["AttributeType"] for e in entries}


def _typed(name: str, value: object, declared: str) -> Value:
    checked = types.check_value(value)
    kind = next(iter(checked))
    if kind != declared:
        raise invalid(
            f"One or more parameter values were invalid: Type mismatch for key "
            f"{name} expected: {declared} actual: {kind}"
        )
    if kind in ("S", "B") and next(iter(checked.values())) in ("", b""):
        raise invalid(
            "One or more parameter values are not valid. A key attribute cannot be "
            "an empty string or binary."
        )
    return checked


def parts_of(table: DynamoTable, key: Item) -> KeyParts:
    """A key from a request. Any attribute that is not part of the key is refused."""
    hash_name, range_name = key_names(table)
    declared = attribute_types(table.attribute_definitions)
    expected = {hash_name} | ({range_name} if range_name else set())
    if set(key) != expected:
        raise invalid("The provided key element does not match the schema")
    return _build(table, key, hash_name, range_name, declared)


def parts_from_item(table: DynamoTable, item: Item) -> KeyParts:
    """The key of a stored or written item. Missing key attributes are refused."""
    hash_name, range_name = key_names(table)
    declared = attribute_types(table.attribute_definitions)
    if hash_name not in item or (range_name and range_name not in item):
        raise invalid(
            f"One or more parameter values were invalid: Missing the key {hash_name} in the item"
        )
    key = {hash_name: item[hash_name]}
    if range_name:
        key[range_name] = item[range_name]
    return _build(table, key, hash_name, range_name, declared)


def _build(
    table: DynamoTable, key: Item, hash_name: str, range_name: str | None, declared: dict[str, str]
) -> KeyParts:
    hk = _typed(hash_name, key[hash_name], declared[hash_name])
    hk_text = types.key_text(hk)
    if types.key_bytes(hk) > types.MAX_PARTITION_BYTES:
        raise invalid(
            "One or more parameter values were invalid: Size of hashkey has exceeded "
            "the maximum size limit of 2048 bytes"
        )
    if range_name is None:
        return KeyParts(hk, None, hk_text, "", types.typed_sort_columns(None))
    rk = _typed(range_name, key[range_name], declared[range_name])
    if types.key_bytes(rk) > types.MAX_SORT_BYTES:
        raise invalid(
            "One or more parameter values are not valid. Aggregated size of all range "
            "keys has exceeded the size limit of 1024 bytes"
        )
    return KeyParts(hk, rk, hk_text, types.key_text(rk), types.typed_sort_columns(rk))


def index_entry(
    table: DynamoTable, index: DynamoIndex, item: Item, base: KeyParts
) -> dict[str, Any] | None:
    """The entry an item makes in one index, or None when the item lacks the index key."""
    hash_name, range_name = _schema(index.key_schema)
    declared = attribute_types(table.attribute_definitions)
    if hash_name not in item or (range_name is not None and range_name not in item):
        return None
    hk = _typed(hash_name, item[hash_name], declared[hash_name])
    rk_cols = types.typed_sort_columns(None)
    if range_name is not None:
        rk_cols = types.typed_sort_columns(
            _typed(range_name, item[range_name], declared[range_name])
        )
    return {
        "hk": types.key_text(hk),
        "rk_cols": rk_cols,
        "base_hk": base.hk_text,
        "base_rk_key": base.rk_key,
        "projected": projection(table, index, item, base),
    }


def projection(table: DynamoTable, index: DynamoIndex, item: Item, base: KeyParts) -> Item:
    """What an index stores of the item, by its projection."""
    kind = index.projection.get("ProjectionType", "KEYS_ONLY")
    if kind == "ALL":
        return item
    keep = set(key_names(table)) | set(index_names(index))
    if kind == "INCLUDE":
        keep |= set(index.projection.get("NonKeyAttributes", []))
    return {name: value for name, value in item.items() if name in keep}


def index_hash_name(index: DynamoIndex) -> str:
    return _schema(index.key_schema)[0]


def index_names(index: DynamoIndex) -> tuple[str, ...]:
    return tuple(e["AttributeName"] for e in index.key_schema)


def index_range_name(index: DynamoIndex) -> str | None:
    return _schema(index.key_schema)[1]
