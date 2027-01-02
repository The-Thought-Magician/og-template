"""The event invoke config of a function through the server (amazon_async_config.py): a put replaces
the config, an update keeps what it does not name, a destination is one of our queues or functions
with a qualifier that exists, and the list pages.

The fixtures and the calls are those of test_compute_amazon_async.py.
"""

from __future__ import annotations

import json

from .conftest import Aws
from .test_compute_amazon_async import (  # noqa: F401  (the fixtures and helpers of the call tests)
    CONFIG,
    FN,
    LAMBDA_ARN,
    NEXT,
    client,
    fake,
    functions_on,
    lambda_call,
    make,
)

FUNCTIONS = "/2015-03-31/functions"


async def _publish(client: Aws, name: str) -> str:
    made = await lambda_call(client, "POST", f"{FUNCTIONS}/{name}/versions", b"{}")
    assert made.status_code == 201
    return str(made.json()["Version"])


async def _alias(client: Aws, name: str, alias: str, version: str) -> None:
    body = json.dumps({"Name": alias, "FunctionVersion": version}).encode()
    made = await lambda_call(client, "POST", f"{FUNCTIONS}/{name}/aliases", body)
    assert made.status_code == 201


async def test_a_null_destination_clears_the_one_it_names(client: Aws, functions_on: None) -> None:
    await make(client, FN)
    await make(client, NEXT)
    body = {"DestinationConfig": {"OnSuccess": {"Destination": LAMBDA_ARN + NEXT}}}
    await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    cleared = {"DestinationConfig": {"OnSuccess": None, "OnFailure": None}}
    put = await lambda_call(client, "PUT", CONFIG, json.dumps(cleared).encode())
    assert put.status_code == 200
    assert put.json().get("DestinationConfig") is None


async def test_a_destination_must_be_an_arn_as_text(client: Aws, functions_on: None) -> None:
    await make(client, FN)
    body = {"DestinationConfig": {"OnFailure": {"Destination": 5}}}
    response = await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
    assert response.status_code == 400
    assert response.json()["message"] == "A Destination is an ARN, as text."


async def test_a_function_destination_names_a_qualifier_that_exists(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    await make(client, NEXT)
    version = await _publish(client, NEXT)
    await _alias(client, NEXT, "live", version)
    for qualifier in ("9", "nope"):
        body = {
            "DestinationConfig": {"OnSuccess": {"Destination": LAMBDA_ARN + NEXT + ":" + qualifier}}
        }
        response = await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
        assert response.status_code == 400
        assert (
            response.json()["message"]
            == "The qualifier of the destination function does not exist."
        )
    for qualifier in (version, "live", "$LATEST"):
        body = {
            "DestinationConfig": {"OnSuccess": {"Destination": LAMBDA_ARN + NEXT + ":" + qualifier}}
        }
        response = await lambda_call(client, "PUT", CONFIG, json.dumps(body).encode())
        assert response.status_code == 200, qualifier


async def test_an_update_keeps_the_age_it_does_not_name(client: Aws, functions_on: None) -> None:
    await make(client, FN)
    first = {"MaximumRetryAttempts": 1, "MaximumEventAgeInSeconds": 600}
    await lambda_call(client, "PUT", CONFIG, json.dumps(first).encode())
    update = await lambda_call(
        client, "POST", CONFIG, json.dumps({"MaximumRetryAttempts": 2}).encode()
    )
    assert update.status_code == 200
    assert update.json()["MaximumRetryAttempts"] == 2
    assert update.json()["MaximumEventAgeInSeconds"] == 600


async def test_a_put_over_a_config_clears_the_fields_it_does_not_name(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    first = {"MaximumRetryAttempts": 1, "MaximumEventAgeInSeconds": 600}
    await lambda_call(client, "PUT", CONFIG, json.dumps(first).encode())
    second = await lambda_call(
        client, "PUT", CONFIG, json.dumps({"MaximumRetryAttempts": 0}).encode()
    )
    assert second.status_code == 200
    assert second.json()["MaximumRetryAttempts"] == 0
    assert second.json().get("MaximumEventAgeInSeconds") is None


async def test_a_config_names_a_version_or_an_alias_that_exists(
    client: Aws, functions_on: None
) -> None:
    await make(client, FN)
    version = await _publish(client, FN)
    await _alias(client, FN, "live", version)
    for qualifier in (version, "live"):
        body = {"MaximumRetryAttempts": 0}
        put = await lambda_call(
            client, "PUT", f"{CONFIG}?Qualifier={qualifier}", json.dumps(body).encode()
        )
        assert put.status_code == 200, qualifier
        assert put.json()["FunctionArn"].endswith(f":function:{FN}:{qualifier}")
    got = await lambda_call(client, "GET", f"{CONFIG}?Qualifier=live")
    assert got.status_code == 200


async def test_the_list_pages_the_configs_of_a_function(client: Aws, functions_on: None) -> None:
    await make(client, FN)
    version = await _publish(client, FN)
    await lambda_call(client, "PUT", CONFIG, json.dumps({"MaximumRetryAttempts": 0}).encode())
    await lambda_call(
        client,
        "PUT",
        f"{CONFIG}?Qualifier={version}",
        json.dumps({"MaximumRetryAttempts": 1}).encode(),
    )
    first = await lambda_call(client, "GET", f"{CONFIG}/list?MaxItems=1")
    assert first.status_code == 200
    assert len(first.json()["FunctionEventInvokeConfigs"]) == 1
    marker = first.json()["NextMarker"]
    second = await lambda_call(client, "GET", f"{CONFIG}/list?Marker={marker}")
    assert len(second.json()["FunctionEventInvokeConfigs"]) == 1
    assert "NextMarker" not in second.json()
