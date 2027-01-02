"""Container Apps and their managed environments, through the server's own routes: the PUT that
makes an app and the PUT that changes it, the environment that an app names or keeps, the GET of
one app, and the app with no ingress. No Azure account is called; the box is the fake of
azure_containers_support.py."""

from typing import Any

import httpx
import pytest

from app.cloud.compute import azure_containers_route as route
from tests.cloud.azure_containers_support import (  # noqa: F401 (the fixtures are used by name)
    APPS,
    ENVS,
    Box,
    box,
    call,
    error_code,
    http,
    owner,
    owner_headers,
    switches,
)

APP_API = route.API_VERSIONS["Microsoft.App"]
ENV_BODY: dict[str, Any] = {"location": "westeurope", "tags": {"team": "a"}, "properties": {}}


def app_body(image: str = "nginx:1", ingress: bool = True) -> dict[str, Any]:
    """An app in the environment env1, with one container of the given image."""
    container = {
        "name": "api",
        "image": image,
        "resources": {"cpu": 0.5, "memory": "1Gi"},
        "env": [{"name": "A", "value": "1"}],
    }
    template = {"containers": [container], "scale": {"minReplicas": 1, "maxReplicas": 1}}
    configuration: dict[str, Any] = {}
    if ingress:
        configuration["ingress"] = {"external": False, "targetPort": 8080}
    properties = {
        "environmentId": f"{ENVS}/env1",
        "configuration": configuration,
        "template": template,
    }
    return {"location": "westeurope", "properties": properties}


async def _env(http: httpx.AsyncClient, headers: dict[str, str]) -> None:
    made = await call(http, "PUT", f"{ENVS}/env1", headers, APP_API, ENV_BODY)
    assert made.status_code == 201, made.text


async def test_a_managed_environment_put_again_is_updated_not_made(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None
) -> None:
    await _env(http, owner_headers)
    again = await call(http, "PUT", f"{ENVS}/env1", owner_headers, APP_API, ENV_BODY)
    assert again.status_code == 200, again.text


async def test_an_environment_that_an_app_uses_cannot_be_deleted_until_the_app_is(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await _env(http, owner_headers)
    made = await call(http, "PUT", f"{APPS}/containerApps/api", owner_headers, APP_API, app_body())
    assert made.status_code == 201, made.text
    refused = await call(http, "DELETE", f"{ENVS}/env1", owner_headers, APP_API)
    assert refused.status_code == 409
    assert error_code(refused) == "EnvironmentInUse"
    await call(http, "DELETE", f"{APPS}/containerApps/api", owner_headers, APP_API)
    removed = await call(http, "DELETE", f"{ENVS}/env1", owner_headers, APP_API)
    assert removed.status_code == 200


async def test_an_app_must_name_an_environment_that_exists_in_the_right_form(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    path = f"{APPS}/containerApps/api"
    missing = app_body()
    missing["properties"]["environmentId"] = f"{ENVS}/absent"
    not_found = await call(http, "PUT", path, owner_headers, APP_API, missing)
    assert not_found.status_code == 404
    assert error_code(not_found) == "ResourceNotFound"
    await _env(http, owner_headers)
    malformed = app_body()
    malformed["properties"]["environmentId"] = "env1"
    bad_form = await call(http, "PUT", path, owner_headers, APP_API, malformed)
    assert bad_form.status_code == 400
    assert error_code(bad_form) == "InvalidRequestContent"


async def test_an_app_names_its_environment_once_or_twice_with_the_same_id(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await _env(http, owner_headers)
    path = f"{APPS}/containerApps/api"
    none_given = app_body()
    none_given["properties"].pop("environmentId")
    no_env = await call(http, "PUT", path, owner_headers, APP_API, none_given)
    assert no_env.status_code == 400
    assert error_code(no_env) == "InvalidRequestContent"
    two = app_body()
    two["properties"]["managedEnvironmentId"] = f"{ENVS}/env2"
    clash = await call(http, "PUT", path, owner_headers, APP_API, two)
    assert clash.status_code == 400
    same = app_body()
    same["properties"]["managedEnvironmentId"] = f"{ENVS}/env1"
    made = await call(http, "PUT", path, owner_headers, APP_API, same)
    assert made.status_code == 201, made.text


async def test_an_app_without_ingress_has_no_address_and_no_host_port(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await _env(http, owner_headers)
    path = f"{APPS}/containerApps/worker"
    made = await call(http, "PUT", path, owner_headers, APP_API, app_body(ingress=False))
    assert made.status_code == 201, made.text
    got = await call(http, "GET", path, owner_headers, APP_API)
    assert got.status_code == 200
    properties = got.json()["properties"]
    assert properties["configuration"]["ingress"] is None
    assert properties["latestRevisionFqdn"] == ""


async def test_a_put_on_an_existing_app_updates_it_and_counts_a_new_revision_only_on_a_new_template(
    http: httpx.AsyncClient, owner_headers: dict[str, str], box: Box
) -> None:
    await _env(http, owner_headers)
    path = f"{APPS}/containerApps/api"
    made = await call(http, "PUT", path, owner_headers, APP_API, app_body())
    assert made.status_code == 201, made.text
    assert made.json()["properties"]["latestRevisionName"] == "api--1"
    same = await call(http, "PUT", path, owner_headers, APP_API, app_body())
    assert same.status_code == 200, same.text
    assert same.json()["properties"]["latestRevisionName"] == "api--1"
    newer = await call(http, "PUT", path, owner_headers, APP_API, app_body(image="nginx:2"))
    assert newer.status_code == 200, newer.text
    assert newer.json()["properties"]["latestRevisionName"] == "api--2"
    assert newer.json()["properties"]["template"]["containers"][0]["image"] == "nginx:2"


@pytest.mark.parametrize(
    "properties",
    [
        "not an object",
        {"publicNetworkAccess": "Disabled"},
        {"appLogsConfiguration": {"destination": "azure-monitor"}},
    ],
)
async def test_an_environment_refuses_properties_this_machine_does_not_build(
    http: httpx.AsyncClient, owner_headers: dict[str, str], switches: None, properties: object
) -> None:
    body = ENV_BODY | {"properties": properties}
    refused = await call(http, "PUT", f"{ENVS}/env9", owner_headers, APP_API, body)
    assert refused.status_code == 400, refused.text
    assert error_code(refused) == "InvalidRequestContent"
    gone = await call(http, "GET", f"{ENVS}/env9", owner_headers, APP_API)
    assert error_code(gone) == "ResourceNotFound"
