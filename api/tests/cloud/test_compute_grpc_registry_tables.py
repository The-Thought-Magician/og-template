"""The gRPC tables of Artifact Registry: every method has a route, and an Any field gets a class
only for a type of the tables."""

import pytest

from app.cloud.compute import grpc_google_registry as door_grpc


def test_every_served_method_has_a_route_and_no_other_does() -> None:
    rows = door_grpc.SERVICES[door_grpc.SERVICE][1]
    assert set(door_grpc.ROUTES) == {method for method, _, _ in rows}


def test_an_any_field_with_a_known_type_gets_its_class() -> None:
    value = {"@type": f"type.googleapis.com/{door_grpc.PACKAGE}.Repository"}
    packed = door_grpc.packed_of({"metadata": value, "response": value})
    assert {field: cls.DESCRIPTOR.name for field, cls in packed.items()} == {
        "metadata": "Repository",
        "response": "Repository",
    }


@pytest.mark.parametrize(
    "value", [{"@type": "type.googleapis.com/other.Thing"}, {"name": "x"}, "text", None]
)
def test_an_any_field_with_an_unknown_type_or_none_gets_no_class(value: object) -> None:
    assert door_grpc.packed_of({"metadata": value, "response": value}) == {}
