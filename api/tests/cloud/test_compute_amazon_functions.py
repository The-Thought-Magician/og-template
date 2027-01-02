"""Lambda over the cloud server: the switch, the refusals, and the calls that keep functions in the
database.

The key of these tests may use every function name: it is made here, with `function_prefix` set to
"".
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

from .conftest import SECRET, Aws

JSON = {"content-type": "application/json"}


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> Aws:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "fn-key", "fn-secret", function_prefix="")
    return Aws(aws.http, "fn-key", "fn-secret")


def code_zip() -> str:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr("app.py", "def handler(event, context):\n    return event\n")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def create_body(name: str) -> bytes:
    body: dict[str, Any] = {
        "FunctionName": name,
        "Runtime": "python3.13",
        "Handler": "app.handler",
        "Role": "arn:aws:iam::000000000000:role/run",
        "Code": {"ZipFile": code_zip()},
    }
    return json.dumps(body).encode()


async def lambda_call(client: Aws, method: str, path: str, body: bytes = b"") -> Any:
    return await client.send(method, path, body, JSON, "lambda")


async def test_functions_are_off_until_the_switch_is_on(fn_client: Aws) -> None:
    use_settings(ComputeSettings.model_validate({}))
    try:
        response = await lambda_call(fn_client, "POST", "/2015-03-31/functions", b"{}")
    finally:
        use_settings(None)
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"
    assert "FUNCTIONS_ENABLED" in response.json()["message"]


async def test_an_unserved_call_is_refused_with_its_reason(
    fn_client: Aws, functions_on: None
) -> None:
    response = await lambda_call(fn_client, "POST", "/2018-10-31/layers/l/versions/1/policy", b"{}")
    assert response.status_code == 400
    assert response.headers["x-amzn-errortype"] == "InvalidParameterValueException"
    assert "not served on this machine" in response.json()["message"]


async def test_a_function_is_created_read_listed_and_deleted(
    fn_client: Aws, functions_on: None
) -> None:
    made = await lambda_call(fn_client, "POST", "/2015-03-31/functions", create_body("hello-one"))
    assert made.status_code == 201
    assert made.json()["FunctionName"] == "hello-one"
    assert made.json()["Runtime"] == "python3.13"

    read = await lambda_call(fn_client, "GET", "/2015-03-31/functions/hello-one")
    assert read.status_code == 200
    assert read.json()["Configuration"]["Handler"] == "app.handler"

    listed = await lambda_call(fn_client, "GET", "/2015-03-31/functions")
    assert [f["FunctionName"] for f in listed.json()["Functions"]] == ["hello-one"]

    gone = await lambda_call(fn_client, "DELETE", "/2015-03-31/functions/hello-one")
    assert gone.status_code == 204
    missing = await lambda_call(fn_client, "GET", "/2015-03-31/functions/hello-one")
    assert missing.status_code == 404
    assert missing.headers["x-amzn-errortype"] == "ResourceNotFoundException"


async def test_a_second_create_of_the_same_name_is_a_conflict(
    fn_client: Aws, functions_on: None
) -> None:
    await lambda_call(fn_client, "POST", "/2015-03-31/functions", create_body("twice-one"))
    again = await lambda_call(fn_client, "POST", "/2015-03-31/functions", create_body("twice-one"))
    assert again.status_code == 409
    assert again.headers["x-amzn-errortype"] == "ResourceConflictException"


async def test_an_invoke_without_the_container_service_is_refused(
    fn_client: Aws, functions_on: None
) -> None:
    set_runtime(None)
    await lambda_call(fn_client, "POST", "/2015-03-31/functions", create_body("call-one"))
    response = await lambda_call(
        fn_client, "POST", "/2015-03-31/functions/call-one/invocations", b"{}"
    )
    assert response.status_code == 400
    assert "container service" in response.json()["message"]
