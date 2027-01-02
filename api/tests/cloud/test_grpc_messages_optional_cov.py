"""Fields written as `optional` in a table keep whether they were set, as proto3 optional does."""

from typing import Any

import pytest
from google.protobuf import json_format

from app.cloud.grpc.messages import build

CLASSES = build(
    "test.optional",
    "test/optional.proto",
    {
        "Child": (("name", 1, "string"),),
        "Holder": (
            ("count", 1, "optional int32"),
            ("flag", 2, "optional bool"),
            ("text", 3, "optional string"),
            ("child", 4, "optional message Child"),
            ("color", 5, "optional enum Holder_Color"),
            ("plain", 6, "int32"),
        ),
    },
    {"Holder_Color": (("COLOR_UNSPECIFIED", 0), ("RED", 1))},
)
HOLDER: Any = CLASSES["Holder"]
OPTIONAL = ("count", "flag", "text", "child", "color")


def test_an_unset_optional_field_is_not_present() -> None:
    message = HOLDER.FromString(HOLDER().SerializeToString())
    assert [message.HasField(name) for name in OPTIONAL] == [False] * len(OPTIONAL)
    assert json_format.MessageToDict(message) == {}


def test_an_explicit_default_is_present_after_the_wire_and_the_json_form() -> None:
    sent = HOLDER(count=0, flag=False, text="", child={}, color=0, plain=0)
    received = HOLDER.FromString(sent.SerializeToString())
    assert all(received.HasField(name) for name in OPTIONAL)
    body = json_format.MessageToDict(received)
    assert body == {
        "count": 0,
        "flag": False,
        "text": "",
        "child": {},
        "color": "COLOR_UNSPECIFIED",
    }
    parsed = json_format.ParseDict(body, HOLDER())
    assert all(parsed.HasField(name) for name in OPTIONAL)
    assert parsed == received


def test_the_descriptor_marks_only_optional_fields_with_a_oneof_of_their_own() -> None:
    oneofs = HOLDER.DESCRIPTOR.oneofs_by_name
    assert set(oneofs) == {f"_{name}" for name in OPTIONAL}
    assert [field.name for field in oneofs["_count"].fields] == ["count"]
    with pytest.raises(ValueError):
        HOLDER().HasField("plain")


@pytest.mark.parametrize(
    "kind",
    ["optional repeated string", "repeated optional string", "optional map string string"],
)
def test_optional_of_a_repeated_or_map_field_is_refused(kind: str) -> None:
    with pytest.raises(ValueError, match="not understood"):
        build("test.bad", "test/bad.proto", {"Bad": (("field", 1, kind),)})
