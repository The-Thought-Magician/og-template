"""The REST call that each Cloud Run gRPC method means: its verb, path, query and body."""

from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import grpc_google

P = "projects/p1/locations/l1"
V2 = "google.cloud.run.v2"


@pytest.mark.parametrize(
    ("method", "request_body", "expected"),
    [
        (
            "Services/ListServices",
            {"parent": P, "pageSize": 2, "pageToken": "a b", "showDeleted": True},
            (
                "GET",
                f"/v2/{P}/services",
                "pageSize=2&pageToken=a+b&showDeleted=true",
                {},
            ),
        ),
        (
            "Services/UpdateService",
            {
                "service": {"name": f"{P}/services/s", "description": "d"},
                "updateMask": "description",
                "allowMissing": True,
                "forceNewRevision": True,
            },
            (
                "PATCH",
                f"/v2/{P}/services/s",
                "updateMask=description&allowMissing=true&forceNewRevision=true",
                {"name": f"{P}/services/s", "description": "d"},
            ),
        ),
        (
            "Jobs/RunJob",
            {"name": f"{P}/jobs/j", "overrides": {"taskCount": 2}},
            ("POST", f"/v2/{P}/jobs/j:run", "", {"overrides": {"taskCount": 2}}),
        ),
        (
            "Jobs/DeleteJob",
            {"name": f"{P}/jobs/j", "validateOnly": True, "etag": "e"},
            ("DELETE", f"/v2/{P}/jobs/j", "validateOnly=true&etag=e", {}),
        ),
        (
            "Revisions/GetRevision",
            {"name": f"{P}/workerPools/w/revisions/r:x"},
            ("GET", f"/v2/{P}/workerPools/w/revisions/r%3Ax", "", {}),
        ),
        (
            "Tasks/GetTask",
            {"name": f"{P}/jobs/j/executions/e/tasks/t?a=1"},
            ("GET", f"/v2/{P}/jobs/j/executions/e/tasks/t%3Fa%3D1", "", {}),
        ),
    ],
)
def test_a_grpc_call_is_the_rest_call_it_means(
    method: str, request_body: dict[str, Any], expected: tuple[str, str, str, dict[str, Any]]
) -> None:
    assert grpc_google.form(f"/{V2}.{method}", request_body) == expected


def test_an_update_without_its_resource_is_not_found() -> None:
    with pytest.raises(Refused) as refused:
        grpc_google.form(f"/{V2}.Services/UpdateService", {})
    assert refused.value.status == 404


def test_every_served_method_has_a_route_and_no_other_does() -> None:
    served = {
        (service.rsplit(".", 1)[1], method)
        for service, (_, rows) in grpc_google.SERVICES.items()
        if service.startswith(V2)
        for method, _, _ in rows
    }
    assert set(grpc_google.ROUTES) == served


@pytest.mark.parametrize("name", ["Service", "Revision"])
def test_an_any_field_with_a_known_type_gets_its_class(name: str) -> None:
    value = {"@type": f"type.googleapis.com/{V2}.{name}"}
    packed = grpc_google.packed_of({"metadata": value, "response": value})
    assert {field: cls.DESCRIPTOR.full_name for field, cls in packed.items()} == {
        "metadata": f"{V2}.{name}",
        "response": f"{V2}.{name}",
    }


@pytest.mark.parametrize(
    "value", [{"@type": "type.googleapis.com/other.Thing"}, {"name": "x"}, "text", None]
)
def test_an_any_field_with_an_unknown_type_or_none_gets_no_class(value: object) -> None:
    assert grpc_google.packed_of({"metadata": value, "response": value}) == {}
