"""The gRPC tables of Cloud Run: each field number and name is used once in its message, each method
names a table entry or a shared Google type, and the numbers are those of the .proto files. No
server is started; the tables are only read."""

import pytest

from app.cloud.compute import grpc_google

SHARED = {"google.longrunning.Operation", "google.protobuf.Empty"}


@pytest.mark.parametrize("name", sorted(grpc_google.MESSAGES))
def test_each_field_number_and_name_is_used_once(name: str) -> None:
    fields = grpc_google.MESSAGES[name]
    assert len({number for _, number, _ in fields}) == len(fields), name
    assert len({field for field, _, _ in fields}) == len(fields), name


def test_each_method_names_a_table_entry_or_a_shared_type() -> None:
    for service, (proto, methods) in grpc_google.SERVICES.items():
        assert proto.startswith(grpc_google.GOOGLEAPIS) and proto.endswith(".proto"), service
        names = [method for method, _, _ in methods]
        assert len(names) == len(set(names)), service
        for method, request, response in methods:
            for message in (request, response):
                known = message in grpc_google.MESSAGES or message in SHARED
                assert known, f"{service}.{method} names {message}"


def test_every_table_entry_is_built_as_a_message() -> None:
    assert set(grpc_google._classes()) == set(grpc_google.MESSAGES)


@pytest.mark.parametrize(
    ("message", "field", "number"),
    [
        ("Service", "etag", 99),
        ("Service", "multi_region_settings", 26),
        ("Revision", "container_statuses", 35),
        ("WorkerPoolScaling", "cpu_scaling", 8),
        ("AuditLogConfig", "log_type", 1),
        ("Condition", "type", 1),
        ("DeleteJobRequest", "validate_only", 3),
    ],
)
def test_a_field_has_the_number_of_the_proto(message: str, field: str, number: int) -> None:
    assert {name: at for name, at, _ in grpc_google.MESSAGES[message]}[field] == number
