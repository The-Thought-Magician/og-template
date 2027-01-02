"""Message classes built at start from compact tables of field names, numbers and types.

A message table maps a name to its fields. Each field is (name, number, type), where type is one of:

- a scalar: string, bool, bytes, int32, int64, uint32, uint64, double, float;
- message X, or enum X, where X is a name of this package or a well-known type such as
  google.protobuf.Timestamp. An enum named Outer_Inner is nested in the message Outer (the
  longest such name in the tables), as in the .proto file: enum values share the scope of their
  parent, so two enums of one message may not use the same value name. An enum with no such
  message is at the top of the package;
- repeated T, for any of the above;
- optional T, for a scalar, message or enum that the .proto marks optional: whether it is set is
  kept, so an explicit 0, false or "" is not lost;
- map K V, where K is a scalar and V is a scalar or message X (the map's entry type is made here).

The descriptors are built with `protobuf`, so the classes follow the published .proto files, and
the message names and numbers are written as they are there. Well-known types are taken from the
protobuf package itself.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from google.protobuf import (
    any_pb2,
    descriptor_pb2,
    descriptor_pool,
    duration_pb2,
    empty_pb2,
    field_mask_pb2,
    message_factory,
    struct_pb2,
    timestamp_pb2,
    wrappers_pb2,
)
from google.protobuf.message import Message

F = descriptor_pb2.FieldDescriptorProto
SCALARS = {
    "string": F.TYPE_STRING,
    "bool": F.TYPE_BOOL,
    "bytes": F.TYPE_BYTES,
    "int32": F.TYPE_INT32,
    "int64": F.TYPE_INT64,
    "uint32": F.TYPE_UINT32,
    "uint64": F.TYPE_UINT64,
    "double": F.TYPE_DOUBLE,
    "float": F.TYPE_FLOAT,
}
# The file of each well-known type a table may name, and the module that holds its descriptor.
WELL_KNOWN: dict[str, tuple[str, Any]] = {
    "google.protobuf.Timestamp": ("google/protobuf/timestamp.proto", timestamp_pb2),
    "google.protobuf.Duration": ("google/protobuf/duration.proto", duration_pb2),
    "google.protobuf.Empty": ("google/protobuf/empty.proto", empty_pb2),
    "google.protobuf.FieldMask": ("google/protobuf/field_mask.proto", field_mask_pb2),
    "google.protobuf.Struct": ("google/protobuf/struct.proto", struct_pb2),
    "google.protobuf.Value": ("google/protobuf/struct.proto", struct_pb2),
    "google.protobuf.ListValue": ("google/protobuf/struct.proto", struct_pb2),
    "google.protobuf.Any": ("google/protobuf/any.proto", any_pb2),
    "google.protobuf.BoolValue": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.BytesValue": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.DoubleValue": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.FloatValue": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.Int32Value": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.Int64Value": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.StringValue": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.UInt32Value": ("google/protobuf/wrappers.proto", wrappers_pb2),
    "google.protobuf.UInt64Value": ("google/protobuf/wrappers.proto", wrappers_pb2),
}

Field = tuple[str, int, str]


def _type_of(
    word: str, messages: Mapping[str, Any], enums: Mapping[str, str], package: str
) -> tuple[int, str]:
    """The descriptor type and, for messages and enums, the full type name. `enums` maps each
    enum's table name to its full type name, where it is nested."""
    if word in messages:
        return F.TYPE_MESSAGE, f".{package}.{word}"
    if word in enums:
        return F.TYPE_ENUM, enums[word]
    if word in WELL_KNOWN:
        return F.TYPE_MESSAGE, f".{word}"
    raise ValueError(f"the table names an unknown type: {word}")


def _single(
    words: list[str], messages: Mapping[str, Any], enums: Mapping[str, str], package: str
) -> tuple[int, str | None]:
    if len(words) == 1 and words[0] in SCALARS:
        return SCALARS[words[0]], None
    if len(words) == 2 and words[0] in ("message", "enum"):
        return _type_of(words[1], messages, enums, package)
    raise ValueError(f"a field type is not understood: {' '.join(words)}")


def _add_field(
    owner: Any,
    name: str,
    number: int,
    kind: str,
    messages: Mapping[str, Any],
    enums: Mapping[str, str],
    package: str,
) -> None:
    """Adds one field to `owner`, a message descriptor. A map gets its entry type first."""
    words = kind.split()
    repeated = words[:1] == ["repeated"]
    if repeated:
        words = words[1:]
    field = owner.field.add(name=name, number=number)
    field.label = F.LABEL_REPEATED if repeated else F.LABEL_OPTIONAL
    if words[:1] == ["map"]:
        entry_name = "".join(part.capitalize() for part in name.split("_")) + "Entry"
        entry = owner.nested_type.add(name=entry_name)
        entry.options.map_entry = True
        key_type, _ = _single(words[1:2], messages, enums, package)
        value_type, value_name = _single(words[2:], messages, enums, package)
        entry.field.add(name="key", number=1, type=key_type, label=F.LABEL_OPTIONAL)
        value = entry.field.add(name="value", number=2, type=value_type, label=F.LABEL_OPTIONAL)
        if value_name:
            value.type_name = value_name
        field.type = F.TYPE_MESSAGE
        field.type_name = f".{package}.{owner.name}.{entry_name}"
        field.label = F.LABEL_REPEATED
        return
    if not repeated and words[:1] == ["optional"]:
        words = words[1:]
        # As protoc does: a oneof of this one field, marked as made for its presence.
        field.proto3_optional = True
        field.oneof_index = len(owner.oneof_decl)
        owner.oneof_decl.add(name=f"_{name}")
    field_type, type_name = _single(words, messages, enums, package)
    field.type = field_type
    if type_name:
        field.type_name = type_name


def _dependencies(messages: Mapping[str, Sequence[Field]]) -> list[str]:
    """The well-known files the tables use, each once."""
    files: list[str] = []
    for fields in messages.values():
        for _, _, kind in fields:
            for word in kind.split():
                if word in WELL_KNOWN and WELL_KNOWN[word][0] not in files:
                    files.append(WELL_KNOWN[word][0])
    return files


def _parent_of(enum_name: str, messages: Mapping[str, Any]) -> tuple[str | None, str]:
    """The message an enum is nested in, and the enum's own name there. The parent is the longest
    prefix of the name, cut at an underscore, that is a message of the table."""
    parts = enum_name.split("_")
    for cut in range(len(parts) - 1, 0, -1):
        parent = "_".join(parts[:cut])
        if parent in messages:
            return parent, "_".join(parts[cut:])
    return None, enum_name


def build(
    package: str,
    file_name: str,
    messages: Mapping[str, Sequence[Field]],
    enums: Mapping[str, Sequence[tuple[str, int]]] | None = None,
) -> dict[str, type[Message]]:
    """The message classes of one file, by their short names. Raises ValueError for a table that
    names a type it does not have, or a type it cannot read."""
    enum_values = dict(enums or {})
    proto = descriptor_pb2.FileDescriptorProto(name=file_name, package=package, syntax="proto3")
    dependencies = _dependencies(messages)
    proto.dependency.extend(dependencies)
    made = {name: proto.message_type.add(name=name) for name in messages}
    type_names: dict[str, str] = {}
    for enum_name, values in enum_values.items():
        parent, short = _parent_of(enum_name, messages)
        if parent is None:
            holder = proto.enum_type.add(name=enum_name)
            type_names[enum_name] = f".{package}.{enum_name}"
        else:
            holder = made[parent].enum_type.add(name=short)
            type_names[enum_name] = f".{package}.{parent}.{short}"
        for value_name, number in values:
            holder.value.add(name=value_name, number=number)
    for message_name, fields in messages.items():
        for name, number, kind in fields:
            _add_field(made[message_name], name, number, kind, messages, type_names, package)
    pool = descriptor_pool.DescriptorPool()
    for dependency in dependencies:
        module = next(item for path, item in WELL_KNOWN.values() if path == dependency)
        pool.AddSerializedFile(module.DESCRIPTOR.serialized_pb)
    pool.AddSerializedFile(proto.SerializeToString())
    return {
        name: message_factory.GetMessageClass(pool.FindMessageTypeByName(f"{package}.{name}"))
        for name in messages
    }
