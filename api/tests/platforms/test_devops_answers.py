"""Answers the common test does not give: unusual states, and refusals inside a good answer.

Each platform is set up from its own sample, and answered here by hand.
"""

import json
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from samples import load_sample, platform, use_settings

from app.platforms import PlatformError
from app.platforms.deploys import Deployment
from app.platforms.pipelines import Run


async def ask(
    name: str,
    operation: str,
    argument: object,
    answers: list[object],
    monkeypatch: pytest.MonkeyPatch,
    settings: dict[str, str] | None = None,
) -> object:
    feature, _, file = name.partition("/")
    sample = load_sample(feature, file)
    use_settings(monkeypatch, sample)
    for key, value in (settings or {}).items():
        monkeypatch.setenv(key, value)
    left = iter(answers)

    def answer(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com" or "oauth2" in request.url.path:
            return httpx.Response(200, json={"access_token": "test-access", "expires_in": 3600})
        return httpx.Response(200, json=next(left))

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        method = getattr(platform(feature, file).connect(http), operation)
        return await (method() if argument is None else method(argument))


@pytest.fixture(autouse=True)
def google_account(empty_folder: None) -> None:
    key = (Path(__file__).parent / "test_only_rsa_key.pem").read_bytes()
    serialization.load_pem_private_key(key, None)
    account = {
        "client_email": "deploys@project.iam.gserviceaccount.com",
        "private_key_id": "test-key-id",
        "private_key": key.decode(),
        "token_uri": "https://oauth2.googleapis.com/token",
    }
    Path("account.json").write_text(json.dumps(account))


OPERATION = "projects/my-project/locations/europe-west1/operations/op-1"


def kubernetes(generation: int, status: object) -> dict[str, object]:
    return {"metadata": {"generation": generation}, "spec": {"replicas": 1}, "status": status}


@pytest.mark.parametrize(
    ("name", "operation", "argument", "answers", "result"),
    [
        (
            "deploys/argo_cd",
            "state",
            "abc",
            [{"status": {"operationState": {"syncResult": {"revision": "other"}}}}],
            Deployment("abc", "unknown"),
        ),
        (
            "deploys/aws_lambda",
            "state",
            "old",
            [{"RevisionId": "new"}],
            Deployment("old", "unknown"),
        ),
        (
            "deploys/cloud_run",
            "state",
            OPERATION,
            [{"name": OPERATION, "error": {}}],
            Deployment(OPERATION, "failed"),
        ),
        ("deploys/container_apps", "state", "other", [], Deployment("other", "unknown")),
        ("deploys/fly", "state", "old", [{"instance_id": "new"}], Deployment("old", "unknown")),
        ("deploys/kubernetes", "state", "6", [kubernetes(7, {})], Deployment("6", "unknown")),
        (
            "deploys/kubernetes",
            "state",
            "7",
            [kubernetes(7, {"conditions": [{"reason": "ProgressDeadlineExceeded"}]})],
            Deployment("7", "failed"),
        ),
        (
            "deploys/kubernetes",
            "state",
            "7",
            [kubernetes(7, {"conditions": [{"reason": "Other"}]})],
            Deployment("7", "running"),
        ),
        (
            "deploys/qovery",
            "state",
            "old",
            [{"deployment_request_id": "new"}],
            Deployment("old", "unknown"),
        ),
        (
            "pipelines/github_actions",
            "state",
            "5",
            [{"status": "queued"}],
            Run("5", "pending"),
        ),
    ],
)
async def test_a_state_it_cannot_vouch_for(
    name: str,
    operation: str,
    argument: str,
    answers: list[object],
    result: object,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert await ask(name, operation, argument, answers, monkeypatch) == result


@pytest.mark.parametrize(
    ("name", "operation", "argument", "answers", "code"),
    [
        ("cdn/cloudflare", "purge", ["https://a.example/"], [{"success": False}], "refused"),
        ("deploys/argo_cd", "rollback", "abc", [{"status": {"history": []}}], "not_in_history"),
        ("deploys/argo_cd", "rollback", "abc", [{"status": {"history": 1}}], "unexpected_answer"),
        ("deploys/cloud_run", "state", OPERATION, [[]], "unexpected_answer"),
        ("deploys/kubernetes", "state", "7", [kubernetes(7, [])], "unexpected_answer"),
        ("deploys/cloud_run", "start", "app:2", [{"template": {}}], "not_one_container"),
        ("deploys/cloud_run", "state", "projects/other", [], "not_an_operation_of_this_project"),
        (
            "deploys/container_apps",
            "start",
            "app:2",
            [{"properties": {"template": {"containers": []}}}],
            "not_one_container",
        ),
        ("deploys/fly", "start", "app:2", [{"config": 1}], "unexpected_answer"),
        ("deploys/railway", "state", "d-1", [{"errors": []}], "refused"),
        (
            "metrics/openobserve",
            "send",
            [],
            [{"status": [{"failed": 1}]}],
            "refused",
        ),
        ("pipelines/circleci", "state", "p-1", [{"items": 1}], "unexpected_answer"),
        ("pipelines/circleci", "start", "main", [{"id": True}], "unexpected_answer"),
        ("registries/distribution", "tags", "shop", [{"tags": [1]}], "unexpected_answer"),
        ("registries/harbor", "tags", "a/b", [{}], "unexpected_answer"),
        ("uptime/hyperping", "checks", None, [{}], "unexpected_answer"),
        ("uptime/checkly", "checks", None, [{}], "unexpected_answer"),
        ("uptime/updown", "remove", "a", [{"deleted": False}], "refused"),
        ("uptime/uptimerobot", "checks", None, [{"stat": "fail"}], "refused"),
    ],
)
async def test_an_answer_that_is_no_success(
    name: str,
    operation: str,
    argument: object,
    answers: list[object],
    code: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(PlatformError) as caught:
        await ask(name, operation, argument, answers, monkeypatch)
    assert caught.value.code == code


async def test_a_registry_without_a_password_sends_no_sign_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    empty = {"DISTRIBUTION_USERNAME": "", "DISTRIBUTION_PASSWORD": ""}
    found = await ask("registries/distribution", "tags", "shop", [{"tags": []}], monkeypatch, empty)
    assert found == []
