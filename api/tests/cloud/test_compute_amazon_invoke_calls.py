"""Lambda invoke over HTTP, and the rules of function names, qualifiers and environment variables.
The function runs in a fake runtime that answers with what each test sets; no container runs.

The key may use every function name, so it is made with `function_prefix` set to "", except where a
test makes a key with a prefix of its own.
"""

import json
from collections.abc import AsyncIterator, Iterator
from typing import Any, cast

import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.compute import amazon_functions_invoke as invoke_calls
from app.cloud.compute.amazon_functions_common import use_settings
from app.cloud.compute.amazon_functions_run import Outcome, Runtime, set_runtime
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.containers import ContainerError, ContainerRefused

from .amazon_functions_support import create_body, lambda_call
from .conftest import SECRET, Aws

FUNCTIONS = "/2015-03-31/functions"


class Fake:
    """The runtime of the invoke tests: each call is kept, and its answer is the next one set."""

    def __init__(self) -> None:
        self.payloads: list[bytes] = []
        self.answers: list[Outcome | Exception] = []
        self.spawned: list[bytes] = []

    async def invoke(self, target: Any, payload: bytes, timeout_s: int) -> Outcome:
        self.payloads.append(payload)
        item = self.answers.pop(0) if self.answers else Outcome(payload, None)
        if isinstance(item, Exception):
            raise item
        return item

    def spawn(self, target: Any, payload: bytes, timeout_s: int) -> None:
        self.spawned.append(payload)


class Dice:
    """A random source whose draws are set by the test, so a routing weight is decided."""

    def __init__(self, value: float) -> None:
        self.value = value

    def random(self) -> float:
        return self.value


@pytest.fixture
def functions_on() -> Iterator[None]:
    use_settings(ComputeSettings.model_validate({"functions_enabled": True}))
    yield None
    use_settings(None)


@pytest.fixture
def fake() -> Iterator[Fake]:
    runtime = Fake()
    set_runtime(cast(Runtime, runtime))
    yield runtime
    set_runtime(None)


@pytest.fixture
async def fn_client(aws: Aws, cloud: FastAPI) -> AsyncIterator[Aws]:
    async with cloud.state.sessions.begin() as session:
        await add_key(session, SECRET, None, None, "inv-key", "inv-secret", function_prefix="")
    yield Aws(aws.http, "inv-key", "inv-secret")


async def call(
    client: Aws, name: str, body: bytes = b"{}", headers: dict[str, str] | None = None
) -> Any:
    path = f"{FUNCTIONS}/{name}/invocations"
    return await client.send(
        "POST", path, body, {"content-type": "application/json"} | (headers or {}), "lambda"
    )


async def make(client: Aws, name: str, **extra: Any) -> None:
    made = await lambda_call(
        client, "POST", FUNCTIONS, json.dumps(json.loads(create_body(name)) | extra).encode()
    )
    assert made.status_code == 201, made.text


async def test_a_call_is_answered_with_the_payload_and_its_version(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-one")
    response = await call(fn_client, "inv-one", b'{"a": 1}')
    assert response.status_code == 200
    assert response.content == b'{"a": 1}'
    assert response.headers["x-amz-executed-version"] == "$LATEST"
    assert "x-amz-function-error" not in response.headers


async def test_a_function_error_is_reported_in_a_header(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-two")
    fake.answers.append(Outcome(b'{"errorMessage": "x"}', "Unhandled"))
    response = await call(fn_client, "inv-two")
    assert response.status_code == 200
    assert response.headers["x-amz-function-error"] == "Unhandled"


async def test_a_dry_run_checks_the_call_and_runs_nothing(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-dry")
    response = await call(fn_client, "inv-dry", headers={"x-amz-invocation-type": "DryRun"})
    assert response.status_code == 204
    assert fake.payloads == []


async def test_an_event_call_is_queued_and_answered_at_once(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-event")
    response = await call(fn_client, "inv-event", headers={"x-amz-invocation-type": "Event"})
    assert response.status_code == 202
    assert fake.payloads == []


async def test_an_unknown_invocation_type_is_refused(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-type")
    response = await call(fn_client, "inv-type", headers={"x-amz-invocation-type": "Soon"})
    assert response.status_code == 400


async def test_a_refused_header_is_refused_by_name(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-head")
    response = await call(fn_client, "inv-head", headers={"x-amz-log-type": "Tail"})
    assert response.status_code == 400
    assert "Logs of a call" in response.json()["message"]


async def test_a_payload_over_its_limit_is_refused(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-big")
    big = b"x" * (1024 * 1024 + 1)
    refused = await call(fn_client, "inv-big", big, {"x-amz-invocation-type": "Event"})
    assert refused.status_code == 413
    ok = await call(fn_client, "inv-big", big)
    assert ok.status_code == 200


async def test_the_qualifier_of_the_query_and_the_name_must_agree(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-qual")
    arn = "arn:aws:lambda:us-east-1:000000000000:function:inv-qual:1"
    response = await fn_client.send(
        "POST",
        f"{FUNCTIONS}/{arn}/invocations?Qualifier=2",
        b"{}",
        {"content-type": "application/json"},
        "lambda",
    )
    assert response.status_code == 400


async def test_a_call_to_a_missing_version_is_not_found(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-missing")
    response = await fn_client.send(
        "POST",
        f"{FUNCTIONS}/inv-missing/invocations?Qualifier=9",
        b"{}",
        {"content-type": "application/json"},
        "lambda",
    )
    assert response.status_code == 404


async def test_a_weighted_alias_sends_a_share_of_its_calls_to_the_second_version(
    fn_client: Aws, functions_on: None, fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make(fn_client, "inv-alias")
    versions = []
    for note in ("one", "two"):
        published = await lambda_call(
            fn_client,
            "POST",
            f"{FUNCTIONS}/inv-alias/versions",
            json.dumps({"Description": note}).encode(),
        )
        versions.append(str(published.json()["Version"]))
    alias = {
        "Name": "live",
        "FunctionVersion": versions[0],
        "RoutingConfig": {"AdditionalVersionWeights": {versions[1]: 0.5}},
    }
    await lambda_call(
        fn_client, "POST", f"{FUNCTIONS}/inv-alias/aliases", json.dumps(alias).encode()
    )

    monkeypatch.setattr(invoke_calls, "_rng", Dice(0.1))
    second = await fn_client.send(
        "POST",
        f"{FUNCTIONS}/inv-alias:live/invocations",
        b"{}",
        {"content-type": "application/json"},
        "lambda",
    )
    assert second.headers["x-amz-executed-version"] == versions[1]

    monkeypatch.setattr(invoke_calls, "_rng", Dice(0.9))
    first = await fn_client.send(
        "POST",
        f"{FUNCTIONS}/inv-alias:live/invocations",
        b"{}",
        {"content-type": "application/json"},
        "lambda",
    )
    assert first.headers["x-amz-executed-version"] == versions[0]


async def test_a_container_refusal_is_an_invalid_value_and_a_fault_is_a_server_error(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-fault")
    fake.answers.append(ContainerRefused("Containers are off on this machine."))
    refused = await call(fn_client, "inv-fault")
    assert refused.status_code == 400
    assert refused.headers["x-amzn-errortype"] == "InvalidParameterValueException"

    fake.answers.append(ContainerError("The box broke."))
    broken = await call(fn_client, "inv-fault")
    assert broken.status_code == 500
    assert broken.headers["x-amzn-errortype"] == "ServiceException"


async def test_a_name_must_be_a_plain_function_name(fn_client: Aws, functions_on: None) -> None:
    long_name = "x" * 65
    response = await lambda_call(
        fn_client, "POST", FUNCTIONS, json.dumps(json.loads(create_body(long_name))).encode()
    )
    assert response.status_code == 400
    bad = await lambda_call(
        fn_client, "POST", FUNCTIONS, json.dumps(json.loads(create_body("bad.name"))).encode()
    )
    assert bad.status_code == 400


async def test_a_key_may_make_only_the_names_of_its_prefix(
    cloud: FastAPI, aws: Aws, functions_on: None
) -> None:
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-fn", "app-fn-secret", function_prefix="app-"
        )
    limited = Aws(aws.http, "app-fn", "app-fn-secret")
    denied = await lambda_call(
        limited, "POST", FUNCTIONS, json.dumps(json.loads(create_body("other-fn"))).encode()
    )
    assert denied.status_code == 403
    assert "may not use that function name" in denied.json()["message"]


async def test_a_qualifier_must_be_a_version_or_alias_name(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-qname")
    response = await fn_client.send(
        "POST",
        f"{FUNCTIONS}/inv-qname/invocations?Qualifier=bad%20name",
        b"{}",
        {"content-type": "application/json"},
        "lambda",
    )
    assert response.status_code == 400


async def test_an_environment_is_checked_name_by_name(fn_client: Aws, functions_on: None) -> None:
    for environment in (
        {"Variables": "not-a-map"},
        {"Variables": {"1BAD": "x"}},
        {"Variables": {"OK": 5}},
        {"Variables": {"OK": "a\x00b"}},
        {"Variables": {"BIG": "x" * 5000}},
    ):
        body = json.loads(create_body("env-one")) | {"Environment": environment}
        response = await lambda_call(fn_client, "POST", FUNCTIONS, json.dumps(body).encode())
        assert response.status_code == 400, environment
    empty = json.loads(create_body("env-two")) | {"Environment": {"Variables": None}}
    made = await lambda_call(fn_client, "POST", FUNCTIONS, json.dumps(empty).encode())
    assert made.status_code == 201
    assert "Environment" not in made.json() or made.json()["Environment"] == {}


async def test_an_alias_without_routing_runs_its_own_version(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-plain")
    published = await lambda_call(fn_client, "POST", f"{FUNCTIONS}/inv-plain/versions", b"{}")
    version = str(published.json()["Version"])
    alias = {"Name": "plain", "FunctionVersion": version}
    await lambda_call(
        fn_client, "POST", f"{FUNCTIONS}/inv-plain/aliases", json.dumps(alias).encode()
    )
    response = await fn_client.send(
        "POST",
        f"{FUNCTIONS}/inv-plain:plain/invocations",
        b"{}",
        {"content-type": "application/json"},
        "lambda",
    )
    assert response.status_code == 200
    assert response.headers["x-amz-executed-version"] == version


async def test_an_asynchronous_call_is_queued_with_its_body(
    fn_client: Aws, functions_on: None, fake: Fake
) -> None:
    await make(fn_client, "inv-async")
    response = await lambda_call(
        fn_client, "POST", "/2014-11-13/functions/inv-async/invoke-async", b'{"later": true}'
    )
    assert response.status_code == 202
    assert fake.payloads == []
    missing = await lambda_call(
        fn_client, "POST", "/2014-11-13/functions/no-such-fn/invoke-async", b"{}"
    )
    assert missing.status_code == 404
