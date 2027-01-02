"""Lambda event filters over the cloud server: a mapping keeps its filters in the database, and a
bad one is refused.

The key here may use every function name and every queue name. Filter text is read back as it was
sent.
"""

import base64
import io
import json
import zipfile
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_run import set_runtime
from app.cloud.compute.settings_compute import ComputeSettings

from .conftest import SECRET, Aws, arn

JSON = {"content-type": "application/json"}
MAPPINGS = "/2015-03-31/event-source-mappings"
ONE = json.dumps({"body": {"City": ["Seattle"]}})
TWO = json.dumps({"body": {"Temp": [{"numeric": [">", 10, "<=", 20]}]}})


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    set_runtime(None)
    yield None
    use_settings(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> Aws:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, "", "", "filter-key", "filter-secret", function_prefix="")
    return Aws(aws.http, "filter-key", "filter-secret")


def code_zip() -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("app.py", "def handler(event, context):\n    return event\n")
    return base64.b64encode(buf.getvalue()).decode("ascii")


async def make_function(client: Aws, name: str) -> None:
    body: dict[str, Any] = {
        "FunctionName": name,
        "Runtime": "python3.13",
        "Handler": "app.handler",
        "Role": "arn:aws:iam::000000000000:role/run",
        "Code": {"ZipFile": code_zip()},
    }
    made = await client.send(
        "POST", "/2015-03-31/functions", json.dumps(body).encode(), JSON, "lambda"
    )
    assert made.status_code == 201


async def lambda_call(
    client: Aws, method: str, path: str, body: dict[str, Any] | None = None
) -> Any:
    raw = json.dumps(body).encode() if body is not None else b""
    return await client.send(method, path, raw, JSON, "lambda")


def criteria(*patterns: str) -> dict[str, Any]:
    return {"Filters": [{"Pattern": p} for p in patterns]}


async def mapping_with(
    client: Aws, queue: str, function: str, filters: dict[str, Any] | None
) -> dict[str, Any]:
    body: dict[str, Any] = {"EventSourceArn": arn(queue), "FunctionName": function}
    if filters is not None:
        body["FilterCriteria"] = filters
    made = await lambda_call(client, "POST", MAPPINGS, body)
    assert made.status_code == 202, made.text
    return made.json()


@pytest.fixture
async def ready(aws: Aws, fn_client: Aws, functions_on: None) -> Aws:
    await aws.queue("filter-q")
    await make_function(fn_client, "filter-fn")
    return fn_client


async def test_a_mapping_is_created_with_its_filters_and_reads_them_back(ready: Aws) -> None:
    made = await mapping_with(ready, "filter-q", "filter-fn", criteria(ONE, TWO))
    assert made["FilterCriteria"] == criteria(ONE, TWO)
    uid = made["UUID"]

    read = await lambda_call(ready, "GET", f"{MAPPINGS}/{uid}")
    assert read.status_code == 200
    assert read.json()["FilterCriteria"] == criteria(ONE, TWO)

    listed = await lambda_call(ready, "GET", f"{MAPPINGS}?EventSourceArn={arn('filter-q')}")
    assert [m["UUID"] for m in listed.json()["EventSourceMappings"]] == [uid]


async def test_a_mapping_without_filters_shows_none(ready: Aws) -> None:
    made = await mapping_with(ready, "filter-q", "filter-fn", None)
    assert "FilterCriteria" not in made


async def test_an_empty_criteria_is_the_same_as_none(ready: Aws) -> None:
    made = await mapping_with(ready, "filter-q", "filter-fn", {})
    assert "FilterCriteria" not in made


async def test_an_update_replaces_the_filters_and_an_empty_one_removes_them(ready: Aws) -> None:
    uid = (await mapping_with(ready, "filter-q", "filter-fn", criteria(ONE)))["UUID"]

    changed = await lambda_call(
        ready, "PUT", f"{MAPPINGS}/{uid}", {"FilterCriteria": criteria(TWO)}
    )
    assert changed.status_code == 202
    assert changed.json()["FilterCriteria"] == criteria(TWO)

    cleared = await lambda_call(ready, "PUT", f"{MAPPINGS}/{uid}", {"FilterCriteria": {}})
    assert cleared.status_code == 202
    assert "FilterCriteria" not in cleared.json()


async def test_a_bad_filter_on_create_is_refused_and_nothing_is_stored(ready: Aws) -> None:
    bad = criteria('{"body": {"A": [{"wildcard": "x*"}]}}')
    response = await lambda_call(
        ready,
        "POST",
        MAPPINGS,
        {"EventSourceArn": arn("filter-q"), "FunctionName": "filter-fn", "FilterCriteria": bad},
    )
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"
    assert "operators" in response.json()["message"]

    listed = await lambda_call(ready, "GET", f"{MAPPINGS}?EventSourceArn={arn('filter-q')}")
    assert listed.json()["EventSourceMappings"] == []


async def test_a_bad_filter_on_update_keeps_the_old_filters(ready: Aws) -> None:
    uid = (await mapping_with(ready, "filter-q", "filter-fn", criteria(ONE)))["UUID"]
    response = await lambda_call(
        ready, "PUT", f"{MAPPINGS}/{uid}", {"FilterCriteria": {"Filters": [{"Pattern": "nope"}]}}
    )
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"

    read = await lambda_call(ready, "GET", f"{MAPPINGS}/{uid}")
    assert read.json()["FilterCriteria"] == criteria(ONE)


async def test_more_than_five_filters_are_refused(ready: Aws) -> None:
    six = criteria(*([ONE] * 6))
    response = await lambda_call(
        ready,
        "POST",
        MAPPINGS,
        {"EventSourceArn": arn("filter-q"), "FunctionName": "filter-fn", "FilterCriteria": six},
    )
    assert response.status_code == 400
    assert "up to 5 filters" in response.json()["message"]


async def test_a_criteria_without_the_filters_key_is_refused(ready: Aws) -> None:
    response = await lambda_call(
        ready,
        "POST",
        MAPPINGS,
        {
            "EventSourceArn": arn("filter-q"),
            "FunctionName": "filter-fn",
            "FilterCriteria": {"Other": []},
        },
    )
    assert response.status_code == 400
    assert "Filters" in response.json()["message"]


async def test_a_destination_on_a_queue_mapping_is_refused(ready: Aws) -> None:
    response = await lambda_call(
        ready,
        "POST",
        MAPPINGS,
        {
            "EventSourceArn": arn("filter-q"),
            "FunctionName": "filter-fn",
            "DestinationConfig": {"OnFailure": {"Destination": arn("dead")}},
        },
    )
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"
    assert "DestinationConfig" in response.json()["message"]
