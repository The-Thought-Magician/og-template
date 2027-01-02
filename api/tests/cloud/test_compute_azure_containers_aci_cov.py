"""Container groups through the server's door, with a fake driver in place of Docker: each call
of the service, the owner's prefix in front of each name, the refusals before and after the
driver, and the state that a group reads back."""

from typing import Any

import httpx
import pytest

from app.cloud.compute import azure_containers_route as route
from app.cloud.compute.settings_azure_containers import azure_containers_settings
from app.cloud.containers import ContainerError
from tests.cloud.azure_containers_support import (  # noqa: F401 (the fixtures are used by name)
    GROUPS,
    Box,
    box,
    call,
    error_code,
    http,
    limited,
    limited_headers,
    owner,
    owner_headers,
    switches,
)

CI_API = route.API_VERSIONS["Microsoft.ContainerInstance"]
WEB = f"{GROUPS}/web"


def group(**props: Any) -> dict[str, Any]:
    """A group the machine builds: one container, one private address, and a secure variable."""
    container = {
        "name": "app",
        "properties": {
            "image": "alpine:3",
            "command": ["sleep", "60"],
            "ports": [{"port": 80}],
            "environmentVariables": [
                {"name": "MODE", "value": "x"},
                {"name": "TOKEN", "secureValue": "s3cret"},
            ],
            "resources": {"requests": {"cpu": 1.0, "memoryInGB": 1.0}},
        },
    }
    base: dict[str, Any] = {
        "osType": "Linux",
        "restartPolicy": "Never",
        "containers": [container],
        "ipAddress": {"type": "Private", "ports": [{"protocol": "TCP", "port": 80}]},
    }
    base.update(props)
    return {"location": "westeurope", "tags": {"team": "a"}, "properties": base}


async def raw_put(
    http: httpx.AsyncClient, path: str, headers: dict[str, str], content: bytes
) -> httpx.Response:
    """A PUT with the body as sent, for the bodies that are not JSON objects."""
    return await http.request(
        "PUT",
        path,
        params={"api-version": CI_API},
        headers=headers,
        content=content,
    )


async def test_a_group_is_made_and_read_back_with_its_secret_left_out(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    made = await call(http, "PUT", WEB, owner_headers, CI_API, group())
    assert made.status_code == 201
    payload = made.json()
    assert payload["properties"]["instanceView"]["state"] == "Running"
    assert payload["properties"]["ipAddress"]["ip"] == "127.0.0.1"
    assert "s3cret" not in made.text
    assert box.specs[-1].env == {"MODE": "x", "TOKEN": "s3cret"}
    got = await call(http, "GET", WEB, owner_headers, CI_API)
    assert got.status_code == 200
    echoed = got.json()["properties"]["containers"][0]["properties"]["environmentVariables"]
    assert echoed == [{"name": "MODE", "value": "x"}]


async def test_a_group_without_an_address_reads_back_with_none(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    body = group()
    del body["properties"]["ipAddress"]
    made = await call(http, "PUT", WEB, owner_headers, CI_API, body)
    assert made.status_code == 201
    assert made.json()["properties"]["ipAddress"] is None


async def test_a_replace_runs_the_group_again_and_answers_200(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    replaced = await call(http, "PUT", WEB, owner_headers, CI_API, group())
    assert replaced.status_code == 200
    assert len(box.specs) == 2
    assert box.removed == [box.settings.container_name_prefix + "web"]


async def test_a_refused_replace_leaves_the_running_group_alone(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    body = group(restartPolicy="Always")
    refused = await call(http, "PUT", WEB, owner_headers, CI_API, body)
    assert refused.status_code == 400
    assert error_code(refused) == "InvalidRequestContent"
    assert box.removed == []
    got = await call(http, "GET", WEB, owner_headers, CI_API)
    assert got.json()["properties"]["instanceView"]["state"] == "Running"


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (b"", "needs a JSON body"),
        (b"{", "not valid JSON"),
        (b"[" * 100000, "not valid JSON"),
        (b"[]", "must be a JSON object"),
    ],
)
async def test_a_body_that_is_not_a_json_object_is_refused_and_nothing_runs(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    box: Box,
    content: bytes,
    message: str,
) -> None:
    response = await raw_put(http, WEB, owner_headers, content)
    assert response.status_code == 400
    assert message in response.json()["error"]["message"]
    assert box.specs == []


async def test_a_body_nested_too_deeply_is_refused(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    nested: list[Any] = []
    for _ in range(14):
        nested = [nested]
    response = await call(
        http, "PUT", WEB, owner_headers, CI_API, {"location": "westeurope", "tags": nested}
    )
    assert error_code(response) == "InvalidRequestContent"
    assert "nested too deeply" in response.json()["error"]["message"]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"location": 5}, "InvalidRequestContent"),
        ({"tags": "team"}, "InvalidRequestContent"),
    ],
)
async def test_location_and_tags_must_be_text_and_an_object(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    box: Box,
    change: dict[str, Any],
    code: str,
) -> None:
    body = group() | change
    response = await call(http, "PUT", WEB, owner_headers, CI_API, body)
    assert response.status_code == 400
    assert error_code(response) == code
    assert box.specs == []


async def test_the_owner_sees_every_group_and_the_limited_key_sees_its_own(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    limited_headers: dict[str, str],
    box: Box,
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    await call(http, "PUT", f"{GROUPS}/app-web", owner_headers, CI_API, group())
    owner_list = await call(http, "GET", GROUPS, owner_headers, CI_API)
    assert sorted(item["name"] for item in owner_list.json()["value"]) == ["app-web", "web"]
    limited_list = await call(http, "GET", GROUPS, limited_headers, CI_API)
    assert [item["name"] for item in limited_list.json()["value"]] == ["app-web"]


async def test_a_group_another_key_made_is_not_found_for_the_limited_key(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    limited_headers: dict[str, str],
    box: Box,
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    for method, body in (("GET", None), ("PATCH", {"tags": {}}), ("DELETE", None)):
        response = await call(http, method, WEB, limited_headers, CI_API, body)
        assert response.status_code == 404, method
        assert error_code(response) == "ResourceNotFound"
    still = await call(http, "GET", WEB, owner_headers, CI_API)
    assert still.status_code == 200


async def test_the_limited_key_may_not_make_a_name_outside_its_prefix(
    http: httpx.AsyncClient, limited_headers: dict[str, str], box: Box
) -> None:
    response = await call(http, "PUT", WEB, limited_headers, CI_API, group())
    assert response.status_code == 403
    assert error_code(response) == "AuthorizationFailed"
    assert box.specs == []


async def test_the_limited_key_makes_a_group_with_its_prefix(
    http: httpx.AsyncClient, limited_headers: dict[str, str], box: Box
) -> None:
    made = await call(http, "PUT", f"{GROUPS}/app-api", limited_headers, CI_API, group())
    assert made.status_code == 201


async def test_a_tag_change_is_the_only_patch_and_other_keys_are_refused(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    changed = await call(http, "PATCH", WEB, owner_headers, CI_API, {"tags": {"team": "b"}})
    assert changed.status_code == 200
    assert changed.json()["tags"] == {"team": "b"}
    other = await call(http, "PATCH", WEB, owner_headers, CI_API, {"location": "x"})
    assert other.status_code == 400
    assert error_code(other) == "InvalidRequestContent"


async def test_start_stop_and_restart_move_the_container_and_logs_clamp_the_tail(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    ref = box.settings.container_name_prefix + "web"
    for action, state in (("stop", "Stopped"), ("start", "Running"), ("restart", "Running")):
        response = await call(http, "POST", f"{WEB}/{action}", owner_headers, CI_API, {})
        assert response.status_code == 204, action
        got = await call(http, "GET", WEB, owner_headers, CI_API)
        assert got.json()["properties"]["instanceView"]["state"] == state, action
    for tail, asked in (("5", 5), ("0", 1), ("5000", 1000)):
        logs = await call(
            http,
            "GET",
            f"{WEB}/containers/app/logs",
            owner_headers,
            CI_API,
            extra={"tail": tail},
        )
        assert logs.json() == {"content": f"log of {ref}"}
        assert box.logged[-1] == (ref, asked)
    default = await call(http, "GET", f"{WEB}/containers/app/logs", owner_headers, CI_API)
    assert default.status_code == 200
    assert box.logged[-1] == (ref, 200)


async def test_a_log_request_for_a_missing_group_is_not_found(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    response = await call(http, "GET", f"{WEB}/containers/app/logs", owner_headers, CI_API)
    assert response.status_code == 404
    assert error_code(response) == "ResourceNotFound"


async def test_a_missing_group_cannot_be_started_stopped_or_patched(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    for action in ("start", "stop", "restart"):
        response = await call(http, "POST", f"{WEB}/{action}", owner_headers, CI_API, {})
        assert response.status_code == 404, action
    patched = await call(http, "PATCH", WEB, owner_headers, CI_API, {"tags": {}})
    assert patched.status_code == 404


async def test_delete_removes_the_group_and_its_volumes(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    body = group(
        volumes=[{"name": "data", "emptyDir": {}}],
    )
    body["properties"]["containers"][0]["properties"]["volumeMounts"] = [
        {"name": "data", "mountPath": "/data"}
    ]
    await call(http, "PUT", WEB, owner_headers, CI_API, body)
    assert box.volumes == {"web-data": 1024}
    removed = await call(http, "DELETE", WEB, owner_headers, CI_API)
    assert removed.status_code == 200
    assert box.removed_volumes == ["web-data"]
    gone = await call(http, "GET", WEB, owner_headers, CI_API)
    assert error_code(gone) == "ResourceNotFound"


async def test_the_group_quota_refuses_a_new_group_past_the_limit(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CLOUD_AZURE_CONTAINERS_MAX_GROUPS", "1")
    azure_containers_settings.cache_clear()
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    refused = await call(http, "PUT", f"{GROUPS}/api", owner_headers, CI_API, group())
    assert refused.status_code == 409
    assert error_code(refused) == "QuotaExceeded"
    again = await call(http, "PUT", WEB, owner_headers, CI_API, group())
    assert again.status_code == 200
    azure_containers_settings.cache_clear()


async def test_a_driver_refusal_comes_back_with_the_cloud_code_and_undoes_the_group(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def broken(spec: Any) -> None:
        raise ContainerError("no room for the container")

    monkeypatch.setattr(box, "run", broken)
    refused = await call(http, "PUT", WEB, owner_headers, CI_API, group())
    assert refused.status_code == 409
    assert error_code(refused) == "OperationNotAllowed"
    assert "no room" in refused.json()["error"]["message"]
    gone = await call(http, "GET", WEB, owner_headers, CI_API)
    assert gone.status_code == 404


async def test_with_containers_off_the_state_is_unknown_and_a_start_is_refused(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    box.settings = box.settings.model_copy(update={"cloud_run_containers": False})
    got = await call(http, "GET", WEB, owner_headers, CI_API)
    assert got.json()["properties"]["instanceView"]["state"] == "Unknown"
    started = await call(http, "POST", f"{WEB}/start", owner_headers, CI_API, {})
    assert started.status_code == 409
    assert error_code(started) == "OperationNotAllowed"
    made = await call(http, "PUT", f"{GROUPS}/api", owner_headers, CI_API, group())
    assert made.status_code == 409


async def test_group_calls_that_are_not_built_are_refused(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    for path, method in ((f"{WEB}/start/extra", "POST"), (f"{WEB}/foo", "POST"), (WEB, "POST")):
        response = await call(http, method, path, owner_headers, CI_API, {})
        assert response.status_code == 400, path
        assert error_code(response) == "NotSupported", path


async def test_a_replace_the_driver_refuses_leaves_the_old_group_running_from_its_own_spec(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    real_run = box.run

    async def refuse_the_new_image(spec: Any) -> None:
        if spec.image == "missing:1":
            raise ContainerError("no such image")
        await real_run(spec)

    monkeypatch.setattr(box, "run", refuse_the_new_image)
    body = group()
    body["properties"]["containers"][0]["properties"]["image"] = "missing:1"
    refused = await call(http, "PUT", WEB, owner_headers, CI_API, body)
    assert refused.status_code == 409
    assert error_code(refused) == "OperationNotAllowed"
    got = await call(http, "GET", WEB, owner_headers, CI_API)
    assert got.json()["properties"]["instanceView"]["state"] == "Running"
    assert box.specs[-1].image == "alpine:3"


async def test_a_new_group_the_driver_refuses_is_not_kept(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_image(spec: Any) -> None:
        raise ContainerError("no such image")

    monkeypatch.setattr(box, "run", no_image)
    refused = await call(http, "PUT", WEB, owner_headers, CI_API, group())
    assert refused.status_code == 409
    gone = await call(http, "GET", WEB, owner_headers, CI_API)
    assert error_code(gone) == "ResourceNotFound"


async def test_a_refused_replace_of_a_stopped_group_leaves_it_stopped(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await call(http, "PUT", WEB, owner_headers, CI_API, group())
    await call(http, "POST", f"{WEB}/stop", owner_headers, CI_API, {})

    async def no_image(spec: Any) -> None:
        raise ContainerError("no such image")

    monkeypatch.setattr(box, "run", no_image)
    body = group()
    body["properties"]["containers"][0]["properties"]["image"] = "missing:1"
    refused = await call(http, "PUT", WEB, owner_headers, CI_API, body)
    assert refused.status_code == 409
    got = await call(http, "GET", WEB, owner_headers, CI_API)
    assert got.json()["properties"]["instanceView"]["state"] == "Stopped"
    assert box.boxes == {}
