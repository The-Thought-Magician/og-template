"""The routes of the Azure container and machine calls, through the server's door: which path is
which resource, what each call does, the calls this machine does not build, and the sign-in in
front of them. The parse checks are plain, the rest are calls of the server."""

from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.call import Call, Refused, Request
from app.cloud.compute import azure_containers_route as route
from app.config import Settings
from tests.cloud.azure_containers_support import (  # noqa: F401 (the fixtures are used by name)
    APPS,
    CI,
    ENVS,
    GROUPS,
    RG,
    SUB,
    VMS,
    Box,
    box,
    call,
    error_code,
    http,
    owner,
    owner_headers,
    switches,
)
from tests.cloud.test_compute_azure_vms_disks import body as vm_body

CI_API = route.API_VERSIONS["Microsoft.ContainerInstance"]
APP_API = route.API_VERSIONS["Microsoft.App"]
COMPUTE_API = route.API_VERSIONS["Microsoft.Compute"]
ENV_BODY: dict[str, Any] = {"location": "westeurope", "tags": {"team": "a"}, "properties": {}}


def test_parse_refuses_a_resource_group_path_with_nothing_after_the_group() -> None:
    assert route.parse(f"/subscriptions/{SUB}/resourceGroups/rg") is None


def test_parse_refuses_a_group_path_that_does_not_name_a_provider() -> None:
    assert route.parse(f"/subscriptions/{SUB}/resourceGroups/rg/other/x/y/z") is None


async def answer_direct(
    cloud: FastAPI,
    settings: Settings,
    path: str,
    headers: dict[str, str],
    api: str,
) -> Any:
    """The route's answer for one path, in its own transaction, for the paths that the server never
    sends to the route."""
    request = Request(
        method="GET",
        raw_path=path,
        query=f"api-version={api}",
        headers=headers,
        body=b"",
        request_id="req-direct",
    )
    async with cloud.state.sessions.begin() as session:
        return await route.answer(
            Call(request, session, settings, datetime.now(UTC), cloud.state.sessions, None)
        )


async def test_answer_refuses_a_path_that_is_not_a_resource(
    cloud: FastAPI, cloud_settings: Settings, owner_headers: dict[str, str], switches: None
) -> None:
    with pytest.raises(Refused) as caught:
        await answer_direct(
            cloud, cloud_settings, "/other/thing/here/now", owner_headers, COMPUTE_API
        )
    assert caught.value.code == "InvalidResourceType"


async def test_answer_refuses_a_kind_that_no_route_serves(
    cloud: FastAPI, cloud_settings: Settings, owner_headers: dict[str, str], switches: None
) -> None:
    path = f"{RG}/providers/Microsoft.Compute/disks/d1"
    with pytest.raises(Refused) as caught:
        await answer_direct(cloud, cloud_settings, path, owner_headers, COMPUTE_API)
    assert caught.value.code == "InvalidResourceType"


async def test_a_call_with_no_bearer_is_refused_with_the_arm_sentence(
    http: httpx.AsyncClient, switches: None
) -> None:
    response = await call(http, "GET", GROUPS, {}, CI_API)
    assert response.status_code == 401
    assert error_code(response) == "AuthenticationFailed"


async def test_a_token_for_another_resource_is_refused(
    http: httpx.AsyncClient, owner: dict[str, str], switches: None
) -> None:
    response = await http.post(
        f"/{owner['AZURE_TENANT_ID']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": owner["AZURE_CLIENT_ID"],
            "client_secret": owner["AZURE_CLIENT_SECRET"],
            "scope": "https://vault.azure.net/.default",
        },
    )
    assert response.status_code == 200, response.text
    headers = {"authorization": f"Bearer {response.json()['access_token']}"}
    refused = await call(http, "GET", GROUPS, headers, CI_API)
    assert refused.status_code == 401
    assert error_code(refused) == "AuthenticationFailed"


async def test_the_groups_list_answers_with_a_value_list(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    response = await call(http, "GET", GROUPS, owner_headers, CI_API)
    assert response.status_code == 200
    assert response.json() == {"value": []}


async def test_a_post_to_the_groups_list_is_not_built(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    response = await call(http, "POST", GROUPS, owner_headers, CI_API, {})
    assert response.status_code == 400
    assert error_code(response) == "NotSupported"


@pytest.mark.parametrize("kind", ["operations", "ngroups", "containerGroupProfiles", "locations"])
async def test_the_unbuilt_container_kinds_are_refused_with_the_cloud_code(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None, kind: str
) -> None:
    response = await call(http, "GET", f"{CI}/{kind}", owner_headers, CI_API)
    assert response.status_code == 400
    assert error_code(response) == "NotSupported"


async def test_a_container_app_path_with_no_group_is_refused(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    path = f"/subscriptions/{SUB}/providers/Microsoft.App/containerApps/web"
    response = await call(http, "GET", path, owner_headers, APP_API)
    assert response.status_code == 400
    assert error_code(response) == "InvalidResourceType"


async def test_the_apps_list_answers_and_a_post_to_it_is_not_built(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    listed = await call(http, "GET", f"{APPS}/containerApps", owner_headers, APP_API)
    assert listed.status_code == 200
    assert listed.json() == {"value": []}
    posted = await call(http, "POST", f"{APPS}/containerApps", owner_headers, APP_API, {})
    assert error_code(posted) == "NotSupported"


@pytest.mark.parametrize(
    ("method", "action", "extra"),
    [
        ("POST", "start", "/extra"),
        ("POST", "foo", ""),
        ("POST", "", ""),
    ],
)
async def test_app_calls_that_are_not_built_are_refused(
    http: httpx.AsyncClient,
    owner_headers: dict[str, str],
    switches: None,
    method: str,
    action: str,
    extra: str,
) -> None:
    path = f"{APPS}/containerApps/web" + (f"/{action}" if action else "") + extra
    response = await call(http, method, path, owner_headers, APP_API, {})
    assert response.status_code == 400
    assert error_code(response) == "NotSupported"


async def test_calls_on_a_missing_app_find_nothing(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    base = f"{APPS}/containerApps/web"
    got = await call(http, "GET", base, owner_headers, APP_API)
    assert got.status_code == 404
    assert error_code(got) == "ResourceNotFound"
    for action in ("listSecrets", "start", "stop"):
        response = await call(http, "POST", f"{base}/{action}", owner_headers, APP_API, {})
        assert response.status_code == 404, action
        assert error_code(response) == "ResourceNotFound"


async def test_an_environment_is_made_read_changed_and_removed(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    path = f"{ENVS}/env1"
    made = await call(http, "PUT", path, owner_headers, APP_API, ENV_BODY)
    assert made.status_code == 201
    assert made.json()["tags"] == {"team": "a"}
    listed = await call(http, "GET", ENVS, owner_headers, APP_API)
    assert [item["name"] for item in listed.json()["value"]] == ["env1"]
    got = await call(http, "GET", path, owner_headers, APP_API)
    assert got.status_code == 200
    changed = await call(http, "PATCH", path, owner_headers, APP_API, {"tags": {"team": "b"}})
    assert changed.status_code == 200
    assert changed.json()["tags"] == {"team": "b"}
    removed = await call(http, "DELETE", path, owner_headers, APP_API)
    assert removed.status_code == 200
    gone = await call(http, "GET", path, owner_headers, APP_API)
    assert error_code(gone) == "ResourceNotFound"


async def test_environment_calls_that_are_not_built_are_refused(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    posted = await call(http, "POST", ENVS, owner_headers, APP_API, {})
    assert error_code(posted) == "NotSupported"
    action = await call(http, "GET", f"{ENVS}/env1/foo", owner_headers, APP_API)
    assert error_code(action) == "NotSupported"
    item = await call(http, "POST", f"{ENVS}/env1", owner_headers, APP_API, {})
    assert error_code(item) == "NotSupported"


async def test_the_machines_by_location_answer_and_a_post_is_not_built(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    path = f"/subscriptions/{SUB}/providers/Microsoft.Compute/locations/westeurope/virtualMachines"
    listed = await call(http, "GET", path, owner_headers, COMPUTE_API)
    assert listed.json() == {"value": []}
    posted = await call(http, "POST", path, owner_headers, COMPUTE_API, {})
    assert error_code(posted) == "NotSupported"


async def test_the_machines_of_a_group_answer_with_and_without_the_instance_view(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    listed = await call(http, "GET", VMS, owner_headers, COMPUTE_API)
    assert listed.json() == {"value": []}
    expanded = await call(
        http, "GET", VMS, owner_headers, COMPUTE_API, extra={"$expand": "instanceView"}
    )
    assert expanded.json() == {"value": []}
    posted = await call(http, "POST", VMS, owner_headers, COMPUTE_API, {})
    assert error_code(posted) == "NotSupported"


async def test_machine_calls_that_are_not_built_are_refused(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    extra = await call(http, "GET", f"{VMS}/web/a/b", owner_headers, COMPUTE_API)
    assert error_code(extra) == "NotSupported"
    item = await call(http, "POST", f"{VMS}/web", owner_headers, COMPUTE_API, {})
    assert error_code(item) == "NotSupported"
    unknown = await call(http, "GET", f"{VMS}/web/reboot", owner_headers, COMPUTE_API)
    assert error_code(unknown) == "NotSupported"
    power = await call(http, "GET", f"{VMS}/web/start", owner_headers, COMPUTE_API)
    assert error_code(power) == "NotSupported"


async def test_the_vm_sizes_list_answers_without_a_machine(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    response = await call(http, "GET", f"{VMS}/web/vmSizes", owner_headers, COMPUTE_API)
    assert response.status_code == 200
    assert response.json()["value"]


def app_body() -> dict[str, Any]:
    """An app in the environment env1 of the resource group, with one secret and one container."""
    config = {
        "ingress": {"external": False, "targetPort": 8080},
        "secrets": [{"name": "db", "value": "pw"}],
    }
    container = {
        "name": "api",
        "image": "nginx:1",
        "resources": {"cpu": 0.5, "memory": "1Gi"},
        "env": [{"name": "A", "value": "1"}, {"name": "DB", "secretRef": "db"}],
    }
    template = {"containers": [container], "scale": {"minReplicas": 1, "maxReplicas": 1}}
    properties = {"environmentId": f"{ENVS}/env1", "configuration": config, "template": template}
    return {"location": "westeurope", "properties": properties}


async def test_an_app_is_made_read_run_changed_and_removed(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await call(http, "PUT", f"{ENVS}/env1", owner_headers, APP_API, ENV_BODY)
    path = f"{APPS}/containerApps/api"
    made = await call(http, "PUT", path, owner_headers, APP_API, app_body())
    assert made.status_code == 201, made.text
    listed = await call(http, "GET", f"{APPS}/containerApps", owner_headers, APP_API)
    assert [item["name"] for item in listed.json()["value"]] == ["api"]
    secrets = await call(http, "POST", f"{path}/listSecrets", owner_headers, APP_API, {})
    assert secrets.json() == {"value": [{"name": "db", "value": "pw"}]}
    changed = await call(http, "PATCH", path, owner_headers, APP_API, {"tags": {"team": "b"}})
    assert changed.status_code == 200
    for action in ("stop", "start"):
        response = await call(http, "POST", f"{path}/{action}", owner_headers, APP_API, {})
        assert response.status_code == 200, action
    removed = await call(http, "DELETE", path, owner_headers, APP_API)
    assert removed.status_code == 200
    gone = await call(http, "GET", path, owner_headers, APP_API)
    assert error_code(gone) == "ResourceNotFound"


async def test_a_machine_is_made_read_changed_run_and_removed(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    path = f"{VMS}/web"
    made = await call(http, "PUT", path, owner_headers, COMPUTE_API, vm_body())
    assert made.status_code == 201
    located = (
        f"/subscriptions/{SUB}/providers/Microsoft.Compute/locations/westeurope/virtualMachines"
    )
    listed = await call(http, "GET", located, owner_headers, COMPUTE_API)
    assert [item["name"] for item in listed.json()["value"]] == ["web"]
    got = await call(http, "GET", path, owner_headers, COMPUTE_API)
    assert got.status_code == 200
    expanded = await call(
        http, "GET", path, owner_headers, COMPUTE_API, extra={"$expand": "instanceView"}
    )
    assert "instanceView" in expanded.json()["properties"]
    view = await call(http, "GET", f"{path}/instanceView", owner_headers, COMPUTE_API)
    assert view.status_code == 200
    changed = await call(http, "PATCH", path, owner_headers, COMPUTE_API, {"tags": {"t": "b"}})
    assert changed.status_code == 200
    for action in ("powerOff", "deallocate", "restart", "start"):
        response = await call(http, "POST", f"{path}/{action}", owner_headers, COMPUTE_API, {})
        assert response.status_code == 200, action
    removed = await call(http, "DELETE", path, owner_headers, COMPUTE_API)
    assert removed.status_code == 200
    gone = await call(http, "GET", path, owner_headers, COMPUTE_API)
    assert error_code(gone) == "ResourceNotFound"
