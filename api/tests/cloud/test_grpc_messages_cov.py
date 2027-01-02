"""The message tables of the gRPC server refuse a field whose type is neither a scalar, a message of
the table, an enum of the table, nor a well-known type: build raises ValueError that names the type,
so a typo in a table is found when the server starts, not when a client calls."""

import pytest

from app.cloud.grpc import messages


def test_a_table_field_naming_an_unknown_message_is_refused() -> None:
    with pytest.raises(ValueError, match="the table names an unknown type: Nope"):
        messages.build("pkg.tests", "typo.proto", {"Holder": [("item", 1, "message Nope")]})


def test_a_table_field_naming_a_well_known_type_is_built() -> None:
    built = messages.build(
        "pkg.tests", "known.proto", {"Holder": [("when", 1, "message google.protobuf.Timestamp")]}
    )
    when_type = built["Holder"].DESCRIPTOR.fields_by_name["when"].message_type
    assert when_type is not None
    assert when_type.full_name == "google.protobuf.Timestamp"
