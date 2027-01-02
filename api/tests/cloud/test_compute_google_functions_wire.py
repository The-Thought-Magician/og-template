"""The JSON that the official Google clients need: the types of the packed messages, and the
times of a build. The clients read these as protobuf messages, so a missing type is a refusal."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast

from app.cloud.compute import google_functions_json as j
from app.cloud.compute.tables_google_functions import GoogleBuild
from app.cloud.topics import google_values as v

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)


def test_a_function_operation_says_its_message_types() -> None:
    metadata = j.function_metadata("create", "projects/p/locations/l/functions/f", "", {}, NOW)
    assert metadata["@type"] == "type.googleapis.com/google.cloud.functions.v2.OperationMetadata"
    assert metadata["requestResource"]["@type"] == (
        "type.googleapis.com/google.cloud.functions.v2.Function"
    )


def test_a_build_carries_its_start_and_finish_times_when_it_has_them() -> None:
    row = SimpleNamespace(
        body={"steps": []},
        build_id="b1",
        create_time=NOW,
        start_time=NOW,
        finish_time=NOW,
        project="p",
        location="l",
        status="SUCCESS",
    )
    out = j.build_json(cast(GoogleBuild, row))
    assert out["startTime"] == v.stamp(NOW)
    assert out["finishTime"] == v.stamp(NOW)
