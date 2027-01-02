"""The gRPC tables of Cloud Functions: each field number and name is used once, every method has a
form, and every table builds. No server is started."""

import pytest

from app.cloud.compute import grpc_google_functions as served


@pytest.mark.parametrize("name", sorted(served.MESSAGES))
def test_each_field_number_and_name_is_used_once(name: str) -> None:
    fields = served.MESSAGES[name]
    assert len({number for _, number, _ in fields}) == len(fields), name
    assert len({field for field, _, _ in fields}) == len(fields), name


def test_each_method_has_a_form_and_table_entries() -> None:
    methods = served.SERVICES[served.SERVICE][1]
    assert {name for name, _, _ in methods} == set(served.FORMS)
    for _, request, response in methods:
        assert request in served.classes()
        assert response == served.LRO or response in served.classes()


def test_a_form_puts_each_field_in_its_place() -> None:
    body = {"parent": "projects/p/locations/l", "functionId": "fn a", "function": {"x": 1}}
    assert served.form("/s/CreateFunction", body) == (
        "POST",
        "/v2/projects/p/locations/l/functions",
        "functionId=fn+a",
        {"x": 1},
    )
    upload = {"parent": "projects/p/locations/l", "environment": "GEN_2"}
    assert served.form("/s/GenerateUploadUrl", upload) == (
        "POST",
        "/v2/projects/p/locations/l/functions:generateUploadUrl",
        "",
        {"environment": "GEN_2"},
    )
