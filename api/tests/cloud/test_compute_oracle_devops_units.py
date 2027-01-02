"""OCI DevOps: paths, bodies, the field checks of projects, pipelines and stages, and the refusals
of build runs. No database."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.cloud.call import Refused
from app.cloud.compute import oracle_devops as od
from app.cloud.compute import oracle_devops_rows as rows


def test_only_the_devops_api_version_is_claimed() -> None:
    assert od.matches("/20210630/projects", "", {})
    assert not od.matches("/20260325/functions", "", {})


def test_a_body_is_a_json_object_or_empty() -> None:
    assert od._body(b"") == {}
    assert od._body(b'{"name": "p"}') == {"name": "p"}
    for raw in (b"[]", b"not json", b"\xff"):
        with pytest.raises(Refused):
            od._body(raw)


def test_a_query_keeps_the_first_value_of_each_name() -> None:
    assert od._query("compartmentId=c1&limit=5") == {"compartmentId": "c1", "limit": "5"}


def test_text_and_tags_are_checked() -> None:
    assert rows._text("name", "The name", 10) == "name"
    assert rows._text(None, "The description", 10, required=False) is None
    assert rows._text("", "The description", 10, required=False) is None
    assert rows._text("x" * 10, "The description", 10, required=False) == "x" * 10
    for bad in ("", "x" * 11, None):
        with pytest.raises(Refused):
            rows._text(bad, "The name", 10)
    assert rows._tags(None, "tags") == {}
    assert rows._tags({"a": "b"}, "tags") == {"a": "b"}
    with pytest.raises(Refused):
        rows._tags(["a"], "tags")


def test_parameters_are_a_list_of_named_items() -> None:
    out = rows._parameters({"items": [{"name": "a", "defaultValue": "v"}]})
    assert out == [{"name": "a", "defaultValue": "v", "description": ""}]
    assert rows._parameters(None) == []
    for bad in ({"items": "x"}, {"items": [1]}, {"items": [{"defaultValue": "v"}]}):
        with pytest.raises(Refused):
            rows._parameters(bad)


def test_a_stage_keeps_only_build_fields() -> None:
    body = rows._stage_body(
        {"image": "alpine", "buildSpecFile": "build.json", "displayName": "x", "freeformTags": {}}
    )
    assert body == {"image": "alpine", "buildSpecFile": "build.json"}
    assert "displayName" not in body
    assert "freeformTags" not in body


@pytest.mark.parametrize(
    "body",
    [
        {"buildPipelineStageType": "WAIT"},
        {"unknownField": 1},
        {"stageExecutionTimeoutInSeconds": 5},
        {"image": ""},
    ],
)
def test_a_stage_that_is_not_a_build_or_has_a_bad_field_is_refused(body: dict[str, Any]) -> None:
    with pytest.raises(Refused):
        rows._stage_body(body)


def test_timestamps_end_in_z() -> None:
    assert rows.stamp(None) is None
    assert rows.stamp(datetime(2027, 1, 1, tzinfo=UTC)) == "2027-01-01T00:00:00.000Z"


def test_a_refusal_is_sent_with_its_status_and_request_id() -> None:
    response = od.render(Refused("Conflict", "taken", 409), "rid-1")
    assert response.status_code == 409
    assert response.headers["opc-request-id"] == "rid-1"


async def test_a_build_run_is_refused_when_created_and_never_found() -> None:
    with pytest.raises(Refused) as created:
        await od._route(None, "POST", ("buildRuns",))  # type: ignore[arg-type]
    assert created.value.code == "NotSupported"
    with pytest.raises(Refused) as found:
        await od._route(None, "GET", ("buildRuns", "ocid1.devopsbuildrun.oc1..x"))  # type: ignore[arg-type]
    assert found.value.status == 404
    with pytest.raises(Refused) as cancelled:
        await od._route(None, "POST", ("buildRuns", "x", "actions", "cancel"))  # type: ignore[arg-type]
    assert cancelled.value.status == 404


async def test_an_unknown_path_is_not_found() -> None:
    with pytest.raises(Refused) as error:
        await od._route(None, "GET", ("nothing",))  # type: ignore[arg-type]
    assert error.value.status == 404
