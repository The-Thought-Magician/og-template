"""Lambda event source mappings over HTTP: a queue of ours is read for a function. The mapping is
made, read, listed, changed and deleted, and the sources that are not queues are refused. The key
may use every function and queue name, so it is made with empty prefixes.
"""

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_amazon_lambda import CloudEventSourceMapping

from .amazon_functions_support import create_body, lambda_call
from .conftest import SECRET, Aws, arn

MAPPINGS = "/2015-03-31/event-source-mappings"


@pytest.fixture
def mappings_on() -> Iterator[None]:
    use_settings(
        ComputeSettings.model_validate(
            {"functions_enabled": True, "functions_event_sources_enabled": True}
        )
    )
    yield None
    use_settings(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, "", "", "map-key", "map-secret", function_prefix="")
    yield Aws(aws.http, "map-key", "map-secret")


async def ready(client: Aws, aws: Aws, queue: str = "map-q", function: str = "map-fn") -> None:
    await aws.queue(queue)
    body = create_body(function)
    made = await lambda_call(client, "POST", "/2015-03-31/functions", body)
    assert made.status_code == 201


async def create(client: Aws, **body: Any) -> Any:
    payload = {
        "EventSourceArn": arn("map-q"),
        "FunctionName": "map-fn",
    } | body
    return await lambda_call(client, "POST", MAPPINGS, json.dumps(payload).encode())


async def test_a_mapping_is_made_read_and_described(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    made = await create(fn_client, BatchSize=5, FunctionResponseTypes=["ReportBatchItemFailures"])
    assert made.status_code == 202
    body = made.json()
    assert body["State"] == "Enabled"
    assert body["BatchSize"] == 5
    assert body["MaximumBatchingWindowInSeconds"] == 0
    assert body["EventSourceArn"] == arn("map-q")
    assert body["FunctionArn"] == "arn:aws:lambda:us-east-1:000000000000:function:map-fn"
    assert body["FunctionResponseTypes"] == ["ReportBatchItemFailures"]
    assert body["EventSourceMappingArn"].endswith(":event-source-mapping:" + body["UUID"])

    read = await lambda_call(fn_client, "GET", f"{MAPPINGS}/{body['UUID']}")
    assert read.status_code == 200
    assert read.json()["UUID"] == body["UUID"]


async def test_a_mapping_can_start_disabled_and_carry_scaling_and_filters(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    made = await create(
        fn_client,
        Enabled=False,
        ScalingConfig={"MaximumConcurrency": 4},
        FilterCriteria={"Filters": [{"Pattern": '{"body": {"City": ["Seattle"]}}'}]},
    )
    assert made.status_code == 202
    assert made.json()["State"] == "Disabled"
    assert made.json()["ScalingConfig"] == {"MaximumConcurrency": 4}
    assert (
        made.json()["FilterCriteria"]["Filters"][0]["Pattern"] == '{"body": {"City": ["Seattle"]}}'
    )


@pytest.mark.parametrize(
    "extra",
    [
        {"Topics": ["t"]},
        {"KMSKeyArn": "arn:aws:kms:us-east-1:000000000000:key/x"},
        {"EventSourceArn": "arn:aws:sns:us-east-1:000000000000:topic"},
        {"EventSourceArn": "arn:aws:kinesis:us-east-1:000000000000:stream/s"},
        {"EventSourceArn": "arn:aws:dynamodb:us-east-1:000000000000:table/t/stream/x"},
        {"EventSourceArn": "arn:aws:kafka:us-east-1:000000000000:cluster/c"},
        {"EventSourceArn": "arn:aws:mq:us-east-1:000000000000:broker/b"},
        {"EventSourceArn": "arn:aws:s3:::bucket"},
        {"EventSourceArn": "arn:aws:sqs:eu-west-1:000000000000:map-q"},
        {"EventSourceArn": "arn:aws:sqs:us-east-1:111111111111:map-q"},
        {"EventSourceArn": "arn:aws:sqs:us-east-1:000000000000:no-such-queue"},
        {"EventSourceArn": 7},
        {"EventSourceArn": ""},
        {"FunctionName": None},
        {"BatchSize": 0},
        {"BatchSize": 10001},
        {"MaximumBatchingWindowInSeconds": 301},
        {"FunctionResponseTypes": ["Everything"]},
        {"FunctionResponseTypes": "ReportBatchItemFailures"},
        {"ScalingConfig": {"MaximumConcurrency": 1}},
        {"ScalingConfig": "two"},
        {"Enabled": "yes"},
        {"FilterCriteria": {"Filters": [{"Pattern": "{not json"}]}},
    ],
)
async def test_a_bad_mapping_is_refused(
    aws: Aws, fn_client: Aws, mappings_on: None, extra: dict[str, Any]
) -> None:
    await ready(fn_client, aws)
    body = {"FunctionName": "map-fn", "EventSourceArn": arn("map-q")} | extra
    response = await lambda_call(fn_client, "POST", MAPPINGS, json.dumps(body).encode())
    assert response.status_code >= 400, extra


async def test_a_mapping_of_a_missing_function_or_a_second_time_is_refused(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    missing = await create(fn_client, FunctionName="no-such-fn")
    assert missing.status_code == 404
    first = await create(fn_client)
    assert first.status_code == 202
    again = await create(fn_client)
    assert again.status_code == 409
    assert again.headers["x-amzn-errortype"] == "ResourceConflictException"


async def test_a_key_may_use_only_the_queues_of_its_prefix(
    cloud: FastAPI, aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, "only-", "", "queue-key", "queue-secret", function_prefix="")
    limited = Aws(aws.http, "queue-key", "queue-secret")
    denied = await create(limited)
    assert denied.status_code == 403
    assert "may not use that queue" in denied.json()["message"]


async def test_a_mapping_is_listed_filtered_and_paged(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    await ready(fn_client, aws, queue="map-r", function="map-two")
    await create(fn_client)
    await create(fn_client, EventSourceArn=arn("map-r"), FunctionName="map-two")

    listed = await lambda_call(fn_client, "GET", MAPPINGS)
    assert len(listed.json()["EventSourceMappings"]) == 2

    by_queue = await lambda_call(fn_client, "GET", f"{MAPPINGS}?EventSourceArn={arn('map-r')}")
    assert [m["FunctionArn"].split(":")[-1] for m in by_queue.json()["EventSourceMappings"]] == [
        "map-two"
    ]

    by_function = await lambda_call(fn_client, "GET", f"{MAPPINGS}?FunctionName=map-fn")
    assert len(by_function.json()["EventSourceMappings"]) == 1

    page = await lambda_call(fn_client, "GET", f"{MAPPINGS}?MaxItems=1")
    assert len(page.json()["EventSourceMappings"]) == 1
    assert page.json()["NextMarker"]


async def test_a_mapping_is_changed_and_its_function_can_move(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    await ready(fn_client, aws, function="moved-fn")
    made = await create(fn_client)
    uid = made.json()["UUID"]
    changed = await lambda_call(
        fn_client,
        "PUT",
        f"{MAPPINGS}/{uid}",
        json.dumps(
            {
                "FunctionName": "moved-fn",
                "Enabled": False,
                "BatchSize": 20,
                "MaximumBatchingWindowInSeconds": 5,
                "FunctionResponseTypes": ["ReportBatchItemFailures"],
                "ScalingConfig": None,
            }
        ).encode(),
    )
    assert changed.status_code == 202
    body = changed.json()
    assert body["FunctionArn"].endswith(":function:moved-fn")
    assert body["State"] == "Disabled"
    assert body["BatchSize"] == 20
    assert body["MaximumBatchingWindowInSeconds"] == 5
    assert "ScalingConfig" not in body


async def test_a_change_to_a_missing_function_or_a_bad_flag_is_refused(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    uid = (await create(fn_client)).json()["UUID"]
    missing = await lambda_call(
        fn_client, "PUT", f"{MAPPINGS}/{uid}", json.dumps({"FunctionName": "gone"}).encode()
    )
    assert missing.status_code == 404
    bad = await lambda_call(
        fn_client, "PUT", f"{MAPPINGS}/{uid}", json.dumps({"Enabled": "no"}).encode()
    )
    assert bad.status_code == 400
    unknown = await lambda_call(fn_client, "PUT", f"{MAPPINGS}/no-such", b"{}")
    assert unknown.status_code == 404


async def test_a_mapping_is_deleted_and_is_gone_after(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    uid = (await create(fn_client)).json()["UUID"]
    gone = await lambda_call(fn_client, "DELETE", f"{MAPPINGS}/{uid}")
    assert gone.status_code == 202
    assert gone.json()["State"] == "Deleting"
    assert (await lambda_call(fn_client, "GET", f"{MAPPINGS}/{uid}")).status_code == 404


async def test_the_mappings_of_a_deleted_function_go_too(
    aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    await create(fn_client)
    await lambda_call(fn_client, "DELETE", "/2015-03-31/functions/map-fn")
    assert (await lambda_call(fn_client, "GET", MAPPINGS)).json()["EventSourceMappings"] == []


async def test_a_mapping_keeps_its_state_when_only_its_batch_is_changed(
    cloud: FastAPI, aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    uid = (await create(fn_client, Tags={"team": "ops"})).json()["UUID"]
    changed = await lambda_call(
        fn_client, "PUT", f"{MAPPINGS}/{uid}", json.dumps({"BatchSize": 3}).encode()
    )
    assert changed.json()["BatchSize"] == 3
    assert changed.json()["State"] == "Enabled"


async def test_a_mapping_shows_the_result_of_its_last_batch(
    cloud: FastAPI, aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    uid = (await create(fn_client)).json()["UUID"]
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(
            select(CloudEventSourceMapping).where(CloudEventSourceMapping.uuid == uid)
        )
        assert row is not None
        row.last_result = "2 processed"
    read = await lambda_call(fn_client, "GET", f"{MAPPINGS}/{uid}")
    assert read.json()["LastProcessingResult"] == "2 processed"


async def test_a_key_lists_only_the_mappings_it_may_see(
    cloud: FastAPI, aws: Aws, fn_client: Aws, mappings_on: None
) -> None:
    await ready(fn_client, aws)
    await create(fn_client)
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, "only-", "", "list-key", "list-secret", function_prefix="")
    limited = Aws(aws.http, "list-key", "list-secret")
    listed = await lambda_call(limited, "GET", MAPPINGS)
    assert listed.json()["EventSourceMappings"] == []
