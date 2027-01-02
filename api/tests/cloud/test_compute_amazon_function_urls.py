"""Function URLs over HTTP: one address per function or version, its auth type, its CORS rules and
its invoke mode. The key may use every function name, so it is made with `function_prefix` set to
"".
"""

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

FUNCTIONS = "/2015-03-31/functions"
URL = "/2021-10-31/functions/{name}/url"


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "url-key", "url-secret", function_prefix="")
    yield Aws(aws.http, "url-key", "url-secret")


async def make_function(client: Aws, name: str) -> None:
    response = await lambda_call(client, "POST", FUNCTIONS, create_body(name))
    assert response.status_code == 201


async def make_url(client: Aws, name: str, **body: Any) -> Any:
    payload = {"AuthType": "NONE"} | body
    return await lambda_call(client, "POST", URL.format(name=name), json.dumps(payload).encode())


async def test_an_address_is_made_for_a_function_and_read_back(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "web-one")
    made = await make_url(fn_client, "web-one", Cors={"AllowOrigins": ["*"], "MaxAge": 60})
    assert made.status_code == 201
    body = made.json()
    assert body["FunctionUrl"].startswith("http://test/lambda-url/")
    assert body["FunctionUrl"].endswith("/")
    assert body["AuthType"] == "NONE"
    assert body["InvokeMode"] == "BUFFERED"
    assert body["Cors"] == {"AllowOrigins": ["*"], "MaxAge": 60}
    assert body["FunctionArn"] == "arn:aws:lambda:us-east-1:000000000000:function:web-one"

    read = await lambda_call(fn_client, "GET", URL.format(name="web-one"))
    assert read.json()["FunctionUrl"] == body["FunctionUrl"]


async def test_a_second_address_for_the_same_function_is_a_conflict(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "web-two")
    await make_url(fn_client, "web-two")
    again = await make_url(fn_client, "web-two")
    assert again.status_code == 409
    assert again.headers["x-amzn-errortype"] == "ResourceConflictException"


async def test_an_address_needs_a_known_auth_type_and_invoke_mode(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "web-three")
    missing = await lambda_call(
        fn_client, "POST", URL.format(name="web-three"), json.dumps({}).encode()
    )
    assert missing.status_code == 400
    bad_auth = await make_url(fn_client, "web-three", AuthType="BASIC")
    assert bad_auth.status_code == 400
    streamed = await make_url(fn_client, "web-three", AuthType="NONE", InvokeMode="RESPONSE_STREAM")
    assert streamed.status_code == 400
    assert "not served on this machine" in streamed.json()["message"]
    other_mode = await make_url(fn_client, "web-three", AuthType="NONE", InvokeMode="SOMETHING")
    assert other_mode.status_code == 400


@pytest.mark.parametrize(
    "cors",
    [
        "not-an-object",
        {"AllowCredentials": "yes"},
        {"AllowOrigins": "https://a.example"},
        {"AllowMethods": ["TRACE"]},
        {"MaxAge": 86401},
        {"MaxAge": True},
        {"MaxAge": "60"},
        {"AllowHeaders": ["x"] * 101},
    ],
)
async def test_cors_rules_are_checked_part_by_part(
    fn_client: Aws, functions_on: None, cors: Any
) -> None:
    await make_function(fn_client, "cors-one")
    response = await make_url(fn_client, "cors-one", Cors=cors)
    assert response.status_code == 400, cors


async def test_cors_rules_keep_every_part_they_give(fn_client: Aws, functions_on: None) -> None:
    await make_function(fn_client, "cors-two")
    rules = {
        "AllowCredentials": True,
        "AllowHeaders": ["x-one"],
        "AllowMethods": ["GET", "*"],
        "AllowOrigins": ["https://a.example"],
        "ExposeHeaders": ["x-two"],
        "MaxAge": 0,
    }
    made = await make_url(fn_client, "cors-two", Cors=rules)
    assert made.json()["Cors"] == rules


async def test_a_call_with_the_wrong_qualifier_is_refused(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "qual-one")
    arn = "arn:aws:lambda:us-east-1:000000000000:function:qual-one:1"
    response = await lambda_call(fn_client, "GET", f"{URL.format(name=arn)}?Qualifier=2")
    assert response.status_code == 400
    assert "qualifier" in response.json()["message"]


async def test_a_read_of_a_missing_address_is_not_found(fn_client: Aws, functions_on: None) -> None:
    await make_function(fn_client, "none-one")
    response = await lambda_call(fn_client, "GET", URL.format(name="none-one"))
    assert response.status_code == 404
    assert response.headers["x-amzn-errortype"] == "ResourceNotFoundException"


async def test_an_address_of_a_missing_function_is_not_found(
    fn_client: Aws, functions_on: None
) -> None:
    response = await make_url(fn_client, "no-such-fn")
    assert response.status_code == 404


async def test_an_address_of_a_version_is_made_and_read_apart(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "ver-one")
    published = await lambda_call(fn_client, "POST", f"{FUNCTIONS}/ver-one/versions", b"{}")
    version = str(published.json()["Version"])
    made = await make_url(fn_client, "ver-one", Cors={"AllowOrigins": ["*"]})
    assert made.status_code == 201
    by_version = await lambda_call(
        fn_client, "GET", f"{URL.format(name='ver-one')}?Qualifier={version}"
    )
    assert by_version.status_code == 404
    other = await lambda_call(
        fn_client,
        "POST",
        f"{URL.format(name='ver-one')}?Qualifier={version}",
        json.dumps({"AuthType": "AWS_IAM"}).encode(),
    )
    assert other.status_code == 201
    assert other.json()["FunctionArn"].endswith(":ver-one:" + version)
    assert other.json()["AuthType"] == "AWS_IAM"


async def test_an_address_is_changed_and_its_address_stays(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "upd-one")
    made = await make_url(fn_client, "upd-one")
    address = made.json()["FunctionUrl"]
    changed = await lambda_call(
        fn_client,
        "PUT",
        URL.format(name="upd-one"),
        json.dumps(
            {
                "AuthType": "AWS_IAM",
                "Cors": {"AllowOrigins": ["https://b.example"]},
                "InvokeMode": "BUFFERED",
            }
        ).encode(),
    )
    assert changed.status_code == 200
    assert changed.json()["AuthType"] == "AWS_IAM"
    assert changed.json()["Cors"] == {"AllowOrigins": ["https://b.example"]}
    assert changed.json()["FunctionUrl"] == address


async def test_an_address_update_checks_its_auth_and_mode(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "upd-two")
    await make_url(fn_client, "upd-two")
    bad_auth = await lambda_call(
        fn_client, "PUT", URL.format(name="upd-two"), json.dumps({"AuthType": "X"}).encode()
    )
    assert bad_auth.status_code == 400
    streamed = await lambda_call(
        fn_client,
        "PUT",
        URL.format(name="upd-two"),
        json.dumps({"InvokeMode": "RESPONSE_STREAM"}).encode(),
    )
    assert streamed.status_code == 400
    bad_cors = await lambda_call(
        fn_client, "PUT", URL.format(name="upd-two"), json.dumps({"Cors": "x"}).encode()
    )
    assert bad_cors.status_code == 400


async def test_an_update_of_a_missing_address_is_not_found(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "upd-three")
    response = await lambda_call(fn_client, "PUT", URL.format(name="upd-three"), b"{}")
    assert response.status_code == 404


async def test_an_address_is_deleted(fn_client: Aws, functions_on: None) -> None:
    await make_function(fn_client, "del-one")
    await make_url(fn_client, "del-one")
    gone = await lambda_call(fn_client, "DELETE", URL.format(name="del-one"))
    assert gone.status_code == 204
    assert (await lambda_call(fn_client, "GET", URL.format(name="del-one"))).status_code == 404
    again = await lambda_call(fn_client, "DELETE", URL.format(name="del-one"))
    assert again.status_code == 404


async def test_the_addresses_of_a_function_are_listed_in_pages(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "list-one")
    published = await lambda_call(fn_client, "POST", f"{FUNCTIONS}/list-one/versions", b"{}")
    version = str(published.json()["Version"])
    await make_url(fn_client, "list-one")
    await lambda_call(
        fn_client,
        "POST",
        f"{URL.format(name='list-one')}?Qualifier={version}",
        json.dumps({"AuthType": "NONE"}).encode(),
    )
    first = await lambda_call(fn_client, "GET", f"{URL.format(name='list-one')}s?MaxItems=1")
    assert len(first.json()["FunctionUrlConfigs"]) == 1
    marker = first.json()["NextMarker"]
    second = await lambda_call(
        fn_client, "GET", f"{URL.format(name='list-one')}s?MaxItems=1&Marker={marker}"
    )
    assert len(second.json()["FunctionUrlConfigs"]) == 1
    assert "NextMarker" not in second.json()


async def test_an_address_update_with_no_auth_change_keeps_the_auth(
    fn_client: Aws, functions_on: None
) -> None:
    await make_function(fn_client, "upd-keep")
    await make_url(fn_client, "upd-keep", AuthType="AWS_IAM")
    response = await lambda_call(
        fn_client,
        "PUT",
        URL.format(name="upd-keep"),
        json.dumps({"Cors": {"AllowOrigins": ["*"]}}).encode(),
    )
    assert response.status_code == 200
    assert response.json()["AuthType"] == "AWS_IAM"
