"""Lambda aliases, tags, reserved concurrency and the account numbers, over HTTP and the database.

The key may use every function name, so it is made with `function_prefix` set to "".
"""

import itertools
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.settings_compute import ComputeSettings

from .amazon_functions_support import create_body, lambda_call
from .conftest import SECRET, Aws

FUNCTION = "/2015-03-31/functions/alias-fn"
ARN = "arn:aws:lambda:us-east-1:000000000000:function:alias-fn"
_NOTES = itertools.count(1)
WRITE_CONCURRENCY = "/2017-10-31/functions/alias-fn/concurrency"
CONCURRENCY = "/2019-09-30/functions/alias-fn/concurrency"


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "alias-key", "alias-secret", function_prefix="")
    yield Aws(aws.http, "alias-key", "alias-secret")


@pytest.fixture
async def fn(fn_client: Aws, functions_on: None) -> Aws:
    made = await lambda_call(fn_client, "POST", "/2015-03-31/functions", create_body("alias-fn"))
    assert made.status_code == 201
    return fn_client


async def publish(client: Aws) -> str:
    """Publishes a version. Each one has its own description, since an unchanged $LATEST gives back
    the last version."""
    body = json.dumps({"Description": f"note {next(_NOTES)}"}).encode()
    response = await lambda_call(client, "POST", f"{FUNCTION}/versions", body)
    assert response.status_code == 201
    return str(response.json()["Version"])


async def make_alias(client: Aws, name: str, version: str, **extra: Any) -> Any:
    body = json.dumps({"Name": name, "FunctionVersion": version, **extra}).encode()
    return await lambda_call(client, "POST", f"{FUNCTION}/aliases", body)


async def test_an_alias_points_at_a_published_version(fn: Aws) -> None:
    version = await publish(fn)
    made = await make_alias(fn, "live", version, Description="the live one")
    assert made.status_code == 201
    assert made.json()["Name"] == "live"
    assert made.json()["FunctionVersion"] == version
    assert made.json()["Description"] == "the live one"
    assert made.json()["AliasArn"] == f"{ARN}:live"

    read = await lambda_call(fn, "GET", f"{FUNCTION}/aliases/live")
    assert read.status_code == 200
    assert read.json()["FunctionVersion"] == version


async def test_an_alias_name_must_be_a_valid_name(fn: Aws) -> None:
    version = await publish(fn)
    for bad in ("1234", "bad name!", "x" * 129):
        response = await make_alias(fn, bad, version)
        assert response.status_code == 400, bad
        assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"


async def test_a_missing_alias_name_is_refused(fn: Aws) -> None:
    version = await publish(fn)
    response = await lambda_call(
        fn, "POST", f"{FUNCTION}/aliases", json.dumps({"FunctionVersion": version}).encode()
    )
    assert response.status_code == 400


async def test_an_alias_needs_a_version_number(fn: Aws) -> None:
    for version in ("$LATEST", "latest", ""):
        response = await make_alias(fn, "draft", version)
        assert response.status_code == 400, version
    missing = await lambda_call(
        fn, "POST", f"{FUNCTION}/aliases", json.dumps({"Name": "draft"}).encode()
    )
    assert missing.status_code == 400


async def test_an_alias_of_an_unpublished_version_is_not_found(fn: Aws) -> None:
    response = await make_alias(fn, "early", "7")
    assert response.status_code == 404
    assert response.headers["x-amzn-errortype"] == "ResourceNotFoundException"


async def test_a_second_alias_of_the_same_name_is_a_conflict(fn: Aws) -> None:
    version = await publish(fn)
    await make_alias(fn, "twin", version)
    again = await make_alias(fn, "twin", version)
    assert again.status_code == 409
    assert again.headers["x-amzn-errortype"] == "ResourceConflictException"


async def test_a_routing_config_splits_traffic_to_one_second_version(fn: Aws) -> None:
    first = await publish(fn)
    second = await publish(fn)
    routing = {"AdditionalVersionWeights": {second: 0.25}}
    made = await make_alias(fn, "split", first, RoutingConfig=routing)
    assert made.status_code == 201
    assert made.json()["RoutingConfig"] == routing


async def test_a_routing_config_is_checked(fn: Aws) -> None:
    first = await publish(fn)
    second = await publish(fn)
    cases: list[Any] = [
        {"AdditionalVersionWeights": {second: 0.1, first: 0.2}},
        {"AdditionalVersionWeights": [second]},
        {"AdditionalVersionWeights": {"latest": 0.5}},
        {"AdditionalVersionWeights": {first: 0.5}},
        {"AdditionalVersionWeights": {"99": 0.5}},
        {"AdditionalVersionWeights": {second: 1}},
        {"AdditionalVersionWeights": {second: 0}},
        {"AdditionalVersionWeights": {second: True}},
        {"AdditionalVersionWeights": {second: "0.5"}},
    ]
    for config in cases:
        response = await make_alias(fn, "bad-split", first, RoutingConfig=config)
        assert response.status_code == 400, config


async def test_an_empty_routing_config_is_no_routing(fn: Aws) -> None:
    version = await publish(fn)
    made = await make_alias(fn, "plain", version, RoutingConfig={})
    assert made.status_code == 201
    assert "RoutingConfig" not in made.json()


async def test_a_missing_alias_is_not_found(fn: Aws) -> None:
    response = await lambda_call(fn, "GET", f"{FUNCTION}/aliases/nothing")
    assert response.status_code == 404
    assert "Cannot find alias arn" in response.json()["message"]
    assert (await lambda_call(fn, "DELETE", f"{FUNCTION}/aliases/nothing")).status_code == 404


async def test_an_alias_is_updated_and_a_stale_revision_is_refused(fn: Aws) -> None:
    first = await publish(fn)
    second = await publish(fn)
    made = await make_alias(fn, "moving", first)
    revision = made.json()["RevisionId"]

    stale = await lambda_call(
        fn,
        "PUT",
        f"{FUNCTION}/aliases/moving",
        json.dumps({"RevisionId": "old", "FunctionVersion": second}).encode(),
    )
    assert stale.status_code == 412

    moved = await lambda_call(
        fn,
        "PUT",
        f"{FUNCTION}/aliases/moving",
        json.dumps(
            {
                "RevisionId": revision,
                "FunctionVersion": second,
                "Description": "now second",
                "RoutingConfig": {"AdditionalVersionWeights": {first: 0.5}},
            }
        ).encode(),
    )
    assert moved.status_code == 200
    body = moved.json()
    assert body["FunctionVersion"] == second
    assert body["Description"] == "now second"
    assert body["RoutingConfig"] == {"AdditionalVersionWeights": {first: 0.5}}
    assert body["RevisionId"] != revision


async def test_an_alias_update_can_clear_the_description_and_the_routing(fn: Aws) -> None:
    first = await publish(fn)
    second = await publish(fn)
    await make_alias(
        fn,
        "cleared",
        first,
        Description="gone soon",
        RoutingConfig={"AdditionalVersionWeights": {second: 0.5}},
    )
    response = await lambda_call(
        fn,
        "PUT",
        f"{FUNCTION}/aliases/cleared",
        json.dumps({"Description": None, "RoutingConfig": None}).encode(),
    )
    assert response.status_code == 200
    assert response.json()["Description"] == ""
    assert "RoutingConfig" not in response.json()


async def test_an_alias_update_needs_a_published_version(fn: Aws) -> None:
    version = await publish(fn)
    await make_alias(fn, "steady", version)
    response = await lambda_call(
        fn, "PUT", f"{FUNCTION}/aliases/steady", json.dumps({"FunctionVersion": "9"}).encode()
    )
    assert response.status_code == 404
    bad = await lambda_call(
        fn, "PUT", f"{FUNCTION}/aliases/steady", json.dumps({"FunctionVersion": "$LATEST"}).encode()
    )
    assert bad.status_code == 400


async def test_an_alias_update_moves_only_the_version_when_that_is_all_given(fn: Aws) -> None:
    first = await publish(fn)
    second = await publish(fn)
    await make_alias(fn, "mover", first, Description="kept text")
    response = await lambda_call(
        fn, "PUT", f"{FUNCTION}/aliases/mover", json.dumps({"FunctionVersion": second}).encode()
    )
    assert response.status_code == 200
    assert response.json()["FunctionVersion"] == second
    assert response.json()["Description"] == "kept text"


async def test_an_alias_update_keeps_its_version_when_none_is_given(fn: Aws) -> None:
    version = await publish(fn)
    await make_alias(fn, "kept", version)
    response = await lambda_call(
        fn, "PUT", f"{FUNCTION}/aliases/kept", json.dumps({"Description": "kept"}).encode()
    )
    assert response.status_code == 200
    assert response.json()["FunctionVersion"] == version


async def test_an_alias_is_deleted(fn: Aws) -> None:
    version = await publish(fn)
    await make_alias(fn, "short-lived", version)
    gone = await lambda_call(fn, "DELETE", f"{FUNCTION}/aliases/short-lived")
    assert gone.status_code == 204
    assert (await lambda_call(fn, "GET", f"{FUNCTION}/aliases/short-lived")).status_code == 404


async def test_aliases_are_listed_filtered_and_paged(fn: Aws) -> None:
    first = await publish(fn)
    second = await publish(fn)
    for name in ("a-one", "b-two", "c-three"):
        await make_alias(fn, name, first)
    await make_alias(fn, "d-four", second)

    everything = await lambda_call(fn, "GET", f"{FUNCTION}/aliases")
    assert [a["Name"] for a in everything.json()["Aliases"]] == [
        "a-one",
        "b-two",
        "c-three",
        "d-four",
    ]

    only_second = await lambda_call(fn, "GET", f"{FUNCTION}/aliases?FunctionVersion={second}")
    assert [a["Name"] for a in only_second.json()["Aliases"]] == ["d-four"]

    page_one = await lambda_call(fn, "GET", f"{FUNCTION}/aliases?MaxItems=2")
    assert len(page_one.json()["Aliases"]) == 2
    marker = page_one.json()["NextMarker"]
    page_two = await lambda_call(fn, "GET", f"{FUNCTION}/aliases?MaxItems=2&Marker={marker}")
    assert [a["Name"] for a in page_two.json()["Aliases"]] == ["c-three", "d-four"]
    assert "NextMarker" not in page_two.json()


async def test_a_bad_page_size_is_refused(fn: Aws) -> None:
    for bad in ("many", "0", "10001"):
        response = await lambda_call(fn, "GET", f"{FUNCTION}/aliases?MaxItems={bad}")
        assert response.status_code == 400, bad


async def test_tags_are_set_listed_and_removed(fn: Aws) -> None:
    tagged = await lambda_call(
        fn,
        "POST",
        f"/2017-03-31/tags/{ARN}",
        json.dumps({"Tags": {"team": "ops", "env": "test"}}).encode(),
    )
    assert tagged.status_code == 204

    listed = await lambda_call(fn, "GET", f"/2017-03-31/tags/{ARN}")
    assert listed.json() == {"Tags": {"team": "ops", "env": "test"}}

    removed = await lambda_call(fn, "DELETE", f"/2017-03-31/tags/{ARN}?tagKeys=env")
    assert removed.status_code == 204
    assert (await lambda_call(fn, "GET", f"/2017-03-31/tags/{ARN}")).json() == {
        "Tags": {"team": "ops"}
    }


async def test_an_untag_needs_the_keys_to_remove(fn: Aws) -> None:
    response = await lambda_call(fn, "DELETE", f"/2017-03-31/tags/{ARN}")
    assert response.status_code == 400


async def test_too_many_tags_are_refused(fn: Aws) -> None:
    tags = {f"k{i}": "v" for i in range(51)}
    response = await lambda_call(
        fn, "POST", f"/2017-03-31/tags/{ARN}", json.dumps({"Tags": tags}).encode()
    )
    assert response.status_code == 400
    assert "at most 50 entries" in response.json()["message"]


async def test_tags_added_to_the_ones_a_function_has_are_limited_in_all(fn: Aws) -> None:
    first = {f"old{i}": "v" for i in range(30)}
    second = {f"new{i}": "v" for i in range(30)}
    for tags in (first, second):
        response = await lambda_call(
            fn, "POST", f"/2017-03-31/tags/{ARN}", json.dumps({"Tags": tags}).encode()
        )
    assert response.status_code == 400
    assert "50 tags at most" in response.json()["message"]


async def test_a_tag_on_a_version_or_an_alias_is_refused(fn: Aws) -> None:
    version = await publish(fn)
    response = await lambda_call(
        fn, "POST", f"/2017-03-31/tags/{ARN}:{version}", json.dumps({"Tags": {}}).encode()
    )
    assert response.status_code == 400
    assert "not served on this machine" in response.json()["message"]


async def test_reserved_concurrency_is_set_read_and_removed(fn: Aws) -> None:
    empty = await lambda_call(fn, "GET", CONCURRENCY)
    assert empty.json() == {}

    put = await lambda_call(
        fn,
        "PUT",
        WRITE_CONCURRENCY,
        json.dumps({"ReservedConcurrentExecutions": 2}).encode(),
    )
    assert put.status_code == 200
    assert put.json() == {"ReservedConcurrentExecutions": 2}
    assert (await lambda_call(fn, "GET", CONCURRENCY)).json() == {"ReservedConcurrentExecutions": 2}

    gone = await lambda_call(fn, "DELETE", WRITE_CONCURRENCY)
    assert gone.status_code == 204
    assert (await lambda_call(fn, "GET", CONCURRENCY)).json() == {}


async def test_reserved_concurrency_cannot_be_more_than_the_machine_runs(fn: Aws) -> None:
    for bad in (-1, 5, "two", None):
        response = await lambda_call(
            fn,
            "PUT",
            WRITE_CONCURRENCY,
            json.dumps({"ReservedConcurrentExecutions": bad}).encode(),
        )
        assert response.status_code == 400, bad


async def test_reserved_concurrency_of_all_functions_is_capped(fn: Aws, fn_client: Aws) -> None:
    made = await lambda_call(fn_client, "POST", "/2015-03-31/functions", create_body("alias-two"))
    assert made.status_code == 201
    first = await lambda_call(
        fn,
        "PUT",
        WRITE_CONCURRENCY,
        json.dumps({"ReservedConcurrentExecutions": 3}).encode(),
    )
    assert first.status_code == 200
    over = await lambda_call(
        fn,
        "PUT",
        "/2017-10-31/functions/alias-two/concurrency",
        json.dumps({"ReservedConcurrentExecutions": 2}).encode(),
    )
    assert over.status_code == 400
    assert "more than this machine runs" in over.json()["message"]


async def test_the_account_numbers_are_the_machines_own(fn: Aws) -> None:
    await lambda_call(
        fn,
        "PUT",
        WRITE_CONCURRENCY,
        json.dumps({"ReservedConcurrentExecutions": 1}).encode(),
    )
    response = await lambda_call(fn, "GET", "/2016-08-19/account-settings")
    assert response.status_code == 200
    limit = response.json()["AccountLimit"]
    usage = response.json()["AccountUsage"]
    assert limit["ConcurrentExecutions"] == 4
    assert limit["UnreservedConcurrentExecutions"] == 3
    assert usage["FunctionCount"] == 1
    assert usage["TotalCodeSize"] > 0
