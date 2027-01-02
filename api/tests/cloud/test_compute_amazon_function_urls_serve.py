"""A function's public address: the call becomes an event, the function's answer comes back as the
response, and the CORS rules and the AWS_IAM check are applied. The function runs in a fake runtime
that answers with what each test sets; no container runs.

The key may use every function name, so it is made with `function_prefix` set to "".
"""

import base64
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_run import Outcome, Runtime, set_runtime
from app.cloud.compute.settings_compute import ComputeSettings

from .amazon_functions_support import create_body, lambda_call
from .conftest import SECRET, Aws

FUNCTIONS = "/2015-03-31/functions"


class Echo:
    """The runtime of the tests: each call is kept, and its answer is the next one set, or the
    event itself."""

    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []
        self.answers: list[Outcome] = []

    async def invoke(self, target: Any, payload: bytes, timeout_s: int) -> Outcome:
        self.events.append(json.loads(payload))
        if self.answers:
            return self.answers.pop(0)
        return Outcome(payload, None)


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
def echo() -> Iterator[Echo]:
    runtime = Echo()
    set_runtime(cast(Runtime, runtime))
    yield runtime
    set_runtime(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "serve-key", "serve-secret", function_prefix="")
    yield Aws(aws.http, "serve-key", "serve-secret")


async def address(client: Aws, name: str, **body: Any) -> str:
    """Makes the function and its address; returns the address's ID."""
    made = await lambda_call(client, "POST", FUNCTIONS, create_body(name))
    assert made.status_code == 201
    url = await lambda_call(
        client,
        "POST",
        f"/2021-10-31/functions/{name}/url",
        json.dumps({"AuthType": "NONE"} | body).encode(),
    )
    assert url.status_code == 201
    return str(url.json()["FunctionUrl"]).split("/lambda-url/")[1].strip("/")


async def public(aws: Aws, path: str, **kw: Any) -> httpx.Response:
    return await aws.http.request(kw.pop("method", "GET"), path, **kw)


async def test_the_address_is_off_until_functions_are_on(
    aws: Aws, fn_client: Aws, functions_on: None
) -> None:
    url_id = await address(fn_client, "off-one")
    use_settings(ComputeSettings.model_validate({}))
    try:
        off = await public(aws, f"/lambda-url/{url_id}/")
    finally:
        use_settings(None)
    assert off.status_code == 503
    assert "FUNCTIONS_ENABLED" in off.json()["Message"]


async def test_a_call_becomes_an_event_and_an_answer_that_is_the_body(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "echo-one")
    response = await public(
        aws,
        f"/lambda-url/{url_id}/walk/here?x=1&x=2&y=3",
        method="POST",
        content=b"hello",
        headers={"user-agent": "test-agent", "content-type": "text/plain"},
    )
    assert response.status_code == 200
    event = echo.events[0]
    assert event["rawPath"] == "/walk/here"
    assert event["rawQueryString"] == "x=1&x=2&y=3"
    assert event["queryStringParameters"] == {"x": "1,2", "y": "3"}
    assert event["body"] == "hello"
    assert event["isBase64Encoded"] is False
    assert event["requestContext"]["http"]["method"] == "POST"
    assert event["requestContext"]["http"]["userAgent"] == "test-agent"
    assert event["requestContext"]["apiId"] == url_id
    assert response.json()["version"] == "2.0"


async def test_a_bare_address_is_the_root_path(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "root-one")
    await public(aws, f"/lambda-url/{url_id}")
    assert echo.events[0]["rawPath"] == "/"
    assert "queryStringParameters" not in echo.events[0]
    assert "body" not in echo.events[0]


async def test_a_body_that_is_not_text_goes_as_base64(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "binary-one")
    raw = bytes([0xFF, 0xFE, 0x00, 0x01])
    await public(aws, f"/lambda-url/{url_id}/", method="POST", content=raw)
    event = echo.events[0]
    assert event["isBase64Encoded"] is True
    assert base64.b64decode(event["body"]) == raw


async def test_a_proxy_answer_sets_the_status_headers_and_body(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "proxy-one")
    echo.answers.append(
        Outcome(
            json.dumps({"statusCode": 201, "headers": {"x-one": "1"}, "body": "made"}).encode(),
            None,
        )
    )
    response = await public(aws, f"/lambda-url/{url_id}/")
    assert response.status_code == 201
    assert response.headers["x-one"] == "1"
    assert response.content == b"made"


async def test_a_proxy_answer_can_carry_a_base64_body(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "proxy-two")
    body = base64.b64encode(b"\x00\x01").decode()
    echo.answers.append(
        Outcome(
            json.dumps({"statusCode": 200, "body": body, "isBase64Encoded": True}).encode(),
            None,
        )
    )
    response = await public(aws, f"/lambda-url/{url_id}/")
    assert response.content == b"\x00\x01"


@pytest.mark.parametrize(
    "answer",
    [
        {"statusCode": 700, "body": "x"},
        {"statusCode": "200", "body": "x"},
        {"statusCode": 200, "body": "abc", "isBase64Encoded": True},
    ],
)
async def test_a_broken_proxy_answer_is_a_bad_gateway(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo, answer: dict[str, Any]
) -> None:
    url_id = await address(fn_client, "broken-one")
    echo.answers.append(Outcome(json.dumps(answer).encode(), None))
    response = await public(aws, f"/lambda-url/{url_id}/")
    assert response.status_code == 502
    assert response.json() == {"Message": "Internal Server Error"}


async def test_a_plain_text_answer_is_sent_as_text(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "text-one")
    echo.answers.append(Outcome(b"just words", None))
    response = await public(aws, f"/lambda-url/{url_id}/")
    assert response.content == b"just words"
    assert response.headers["content-type"].startswith("text/plain")


async def test_a_failed_function_answers_a_bare_bad_gateway(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "failed-one")
    echo.answers.append(Outcome(b'{"errorMessage": "stack trace"}', "Unhandled"))
    response = await public(aws, f"/lambda-url/{url_id}/")
    assert response.status_code == 502
    assert b"stack trace" not in response.content


async def test_cors_rules_are_applied_to_an_allowed_origin(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(
        fn_client,
        "cors-serve",
        Cors={
            "AllowOrigins": ["https://a.example"],
            "AllowCredentials": True,
            "AllowMethods": ["GET"],
            "AllowHeaders": ["x-one"],
            "ExposeHeaders": ["x-two"],
            "MaxAge": 30,
        },
    )
    allowed = await public(aws, f"/lambda-url/{url_id}/", headers={"origin": "https://a.example"})
    assert allowed.headers["access-control-allow-origin"] == "https://a.example"
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert allowed.headers["access-control-allow-methods"] == "GET"
    assert allowed.headers["access-control-allow-headers"] == "x-one"
    assert allowed.headers["access-control-expose-headers"] == "x-two"
    assert allowed.headers["access-control-max-age"] == "30"

    other = await public(aws, f"/lambda-url/{url_id}/", headers={"origin": "https://b.example"})
    assert "access-control-allow-origin" not in other.headers


async def test_a_wildcard_origin_is_answered_to_everyone(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "cors-star", Cors={"AllowOrigins": ["*"]})
    response = await public(aws, f"/lambda-url/{url_id}/")
    assert response.headers["access-control-allow-origin"] == "*"


async def test_a_preflight_is_answered_without_the_function(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "preflight-one", Cors={"AllowOrigins": ["*"]})
    response = await public(
        aws,
        f"/lambda-url/{url_id}/",
        method="OPTIONS",
        headers={"origin": "https://a.example", "access-control-request-method": "GET"},
    )
    assert response.status_code == 204
    assert response.headers["access-control-allow-origin"] == "*"
    assert echo.events == []


async def test_an_options_call_without_a_preflight_reaches_the_function(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "options-one", Cors={"AllowOrigins": ["*"]})
    await public(aws, f"/lambda-url/{url_id}/", method="OPTIONS")
    assert len(echo.events) == 1


async def test_an_iam_address_needs_a_signed_call_from_a_key_of_the_function(
    aws: Aws, cloud: FastAPI, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    await lambda_call(fn_client, "POST", FUNCTIONS, create_body("iam-one"))
    made = await lambda_call(
        fn_client,
        "POST",
        "/2021-10-31/functions/iam-one/url",
        json.dumps({"AuthType": "AWS_IAM"}).encode(),
    )
    url_id = str(made.json()["FunctionUrl"]).split("/lambda-url/")[1].strip("/")
    unsigned = await public(aws, f"/lambda-url/{url_id}/")
    assert unsigned.status_code >= 400
    assert echo.events == []

    signed = await lambda_call(fn_client, "GET", f"/lambda-url/{url_id}/")
    assert signed.status_code == 200
    assert len(echo.events) == 1


async def test_an_unknown_address_is_not_found(
    aws: Aws, fn_client: Aws, functions_on: None
) -> None:
    response = await public(aws, "/lambda-url/no-such-id/")
    assert response.status_code == 404
    assert response.json() == {"Message": "The function URL does not exist."}


async def test_a_payload_over_six_megabytes_is_refused(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo
) -> None:
    url_id = await address(fn_client, "large-one")
    response = await public(
        aws, f"/lambda-url/{url_id}/", method="POST", content=b"x" * (6 * 1024 * 1024 + 1)
    )
    assert response.status_code == 413
    assert echo.events == []


@pytest.mark.parametrize("weighted", [True, False])
async def test_an_address_of_an_alias_is_answered_with_its_version(
    aws: Aws, fn_client: Aws, functions_on: None, echo: Echo, weighted: bool
) -> None:
    name = "weighted-one" if weighted else "plain-one"
    made = await lambda_call(fn_client, "POST", FUNCTIONS, create_body(name))
    assert made.status_code == 201
    versions = []
    for note in ("one", "two"):
        published = await lambda_call(
            fn_client,
            "POST",
            f"{FUNCTIONS}/{name}/versions",
            json.dumps({"Description": note}).encode(),
        )
        versions.append(str(published.json()["Version"]))
    alias = {"Name": "live", "FunctionVersion": versions[0]}
    if weighted:
        alias["RoutingConfig"] = {"AdditionalVersionWeights": {versions[1]: 0.5}}
    await lambda_call(fn_client, "POST", f"{FUNCTIONS}/{name}/aliases", json.dumps(alias).encode())
    url = await lambda_call(
        fn_client,
        "POST",
        f"/2021-10-31/functions/{name}/url?Qualifier=live",
        json.dumps({"AuthType": "NONE"}).encode(),
    )
    assert url.status_code == 201
    url_id = str(url.json()["FunctionUrl"]).split("/lambda-url/")[1].strip("/")
    response = await public(aws, f"/lambda-url/{url_id}/")
    assert response.status_code == 200
    assert len(echo.events) == 1
