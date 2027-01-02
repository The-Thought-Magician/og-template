"""Azure Container Registry routes: the paths that no other test reaches (the operations list, the
name check, the lists, the patch, the admin passwords and the usage list), the calls this machine
refuses by name, and one refusal over HTTP in Azure's error shape. Only the ARM sign-in is stubbed
in the door tests; the HTTP test signs in with a real key of this machine."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from httpx import AsyncClient

from app.cloud.call import Refused
from app.cloud.compute import azure_registry_calls
from app.config import Settings
from tests.cloud.azure_containers_support import make_key
from tests.cloud.network_azure_support import (  # noqa: F401 (the fixtures are used by name)
    bearer,
    call,
    error_code,
    http,
)
from tests.cloud.test_compute_azure_registry_more import (  # noqa: F401 (the fixture is used by name)
    API,
    BASE,
    SUB,
    json_of,
    on,
    send,
)

REG = f"{BASE}/registries/myreg1"
RG2 = f"/subscriptions/{SUB}/resourceGroups/rg2/providers/Microsoft.ContainerRegistry"


@pytest.fixture
def switch_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The service on by its environment switch, for a call that goes through the whole server."""
    monkeypatch.setenv("CLOUD_AZURE_REGISTRY", "true")
    azure_registry_calls.use_settings(None)
    yield
    azure_registry_calls.use_settings(None)


async def test_a_provider_path_without_a_resource_type_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"/subscriptions/{SUB}/providers/Microsoft.ContainerRegistry",
        )
    assert refused.value.code == "InvalidResourceType"
    assert refused.value.status == 400


async def test_the_operations_list_names_each_registry_operation(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    listed = json_of(
        await send(
            cloud, cloud_settings, "GET", "/providers/Microsoft.ContainerRegistry/operations"
        )
    )
    names = [item["name"] for item in listed["value"]]
    assert len(names) == 7
    assert names[0] == "Microsoft.ContainerRegistry/registries/read"
    assert listed["value"][0]["display"] == {
        "provider": "Microsoft Container Registry",
        "resource": "registries",
        "operation": "registries/read",
    }


async def test_a_name_check_without_a_subscription_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "POST",
            "/providers/Microsoft.ContainerRegistry/checkNameAvailability",
            {"name": "myreg9", "type": "Microsoft.ContainerRegistry/registries"},
        )
    assert refused.value.code == "InvalidResourceType"


async def test_a_name_check_says_whether_a_name_is_invalid_taken_or_free(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    check = f"/subscriptions/{SUB}/providers/Microsoft.ContainerRegistry/checkNameAvailability"
    kind = "Microsoft.ContainerRegistry/registries"
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    invalid = json_of(
        await send(cloud, cloud_settings, "POST", check, {"name": "ab", "type": kind})
    )
    assert invalid == {
        "nameAvailable": False,
        "reason": "Invalid",
        "message": "The registry name must be 5 to 50 letters and digits.",
    }
    taken = json_of(
        await send(cloud, cloud_settings, "POST", check, {"name": "MyReg1", "type": kind})
    )
    assert taken["nameAvailable"] is False and taken["reason"] == "AlreadyExists"
    free = json_of(
        await send(cloud, cloud_settings, "POST", check, {"name": "myreg2", "type": kind})
    )
    assert free == {"nameAvailable": True}


async def test_the_registries_of_a_subscription_are_listed_and_a_group_filters_them(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    await send(cloud, cloud_settings, "PUT", f"{RG2}/registries/myreg2", {"location": "eastus"})
    everything = json_of(
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"/subscriptions/{SUB}/providers/Microsoft.ContainerRegistry/registries",
        )
    )
    assert [item["name"] for item in everything["value"]] == ["myreg1", "myreg2"]
    in_group = json_of(
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.ContainerRegistry/registries",
        )
    )
    assert [item["name"] for item in in_group["value"]] == ["myreg1"]


async def test_a_registry_call_without_a_subscription_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "GET", "/providers/Microsoft.ContainerRegistry/registries/myreg1"
        )
    assert refused.value.code == "InvalidResourceType"


async def test_a_registry_call_without_a_resource_group_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"/subscriptions/{SUB}/providers/Microsoft.ContainerRegistry/registries/myreg1",
        )
    assert refused.value.code == "InvalidResourceType"


async def test_a_registry_is_read_back_with_this_machines_login_server(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    got = json_of(await send(cloud, cloud_settings, "GET", REG))
    assert got["name"] == "myreg1" and got["sku"] == {"name": "Basic", "tier": "Basic"}
    assert got["properties"]["loginServer"] == "127.0.0.1:8443"


async def test_a_registry_takes_tags_a_sku_and_properties_after_it_is_made(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    patched = json_of(
        await send(
            cloud,
            cloud_settings,
            "PATCH",
            REG,
            {
                "tags": {"env": "dev"},
                "sku": {"name": "Standard"},
                "properties": {"adminUserEnabled": True},
            },
        )
    )
    assert patched["tags"] == {"env": "dev"}
    assert patched["sku"]["name"] == "Standard"
    assert patched["properties"]["adminUserEnabled"] is True


async def test_a_registry_cannot_change_its_location_by_a_patch(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PATCH", REG, {"location": "westus"})
    assert refused.value.code == "InvalidRequestContent"
    assert refused.value.status == 400


async def test_a_registry_takes_only_get_put_patch_and_delete(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", REG)
    assert refused.value.code == "InvalidResourceType"


async def test_an_unknown_action_of_a_registry_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as unknown:
        await send(cloud, cloud_settings, "POST", f"{REG}/unknownAction")
    assert unknown.value.code == "InvalidResourceType"
    with pytest.raises(Refused) as long_path:
        await send(cloud, cloud_settings, "POST", f"{REG}/listCredentials/extra")
    assert long_path.value.code == "NotSupported"


async def test_a_registry_action_this_machine_does_not_build_is_named_with_its_reason(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{REG}/importImage")
    assert refused.value.code == "NotSupported"
    assert "does not reach" in refused.value.message


async def test_a_top_level_call_this_machine_does_not_build_is_named_with_its_reason(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{BASE}/taskRuns")
    assert refused.value.code == "NotSupported"
    assert "needs a build runner" in refused.value.message


async def test_an_unknown_top_level_call_is_refused_as_not_served(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", f"{BASE}/unknownThing")
    assert refused.value.code == "InvalidResourceType"
    assert "not served" in refused.value.message


async def test_the_admin_passwords_regenerate_and_the_usage_answer_through_the_door(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(
        cloud,
        cloud_settings,
        "PUT",
        REG,
        {"location": "eastus", "properties": {"adminUserEnabled": True}},
    )
    listed = json_of(await send(cloud, cloud_settings, "POST", f"{REG}/listCredentials"))
    assert listed["username"] == "myreg1"
    assert [item["name"] for item in listed["passwords"]] == ["password", "password2"]
    regenerated = json_of(
        await send(
            cloud, cloud_settings, "POST", f"{REG}/regenerateCredential", {"name": "password2"}
        )
    )
    assert regenerated["passwords"][0]["value"] == listed["passwords"][0]["value"]
    assert regenerated["passwords"][1]["value"] != listed["passwords"][1]["value"]
    usage = json_of(await send(cloud, cloud_settings, "GET", f"{REG}/listUsages"))
    assert usage["value"] == [
        {
            "name": {"value": "Repositories", "localizedValue": "Repositories"},
            "limit": 100,
            "currentValue": 0,
            "unit": "Count",
        }
    ]


async def test_a_refused_call_over_http_gets_azures_error_body(
    http: AsyncClient,
    cloud: FastAPI,
    cloud_settings: Settings,
    switch_on: None,
) -> None:
    """A registry that is not there is answered by the door as a 404 in the resource manager's
    shape, with the code Azure uses, and the request's id."""
    creds = await make_key(cloud, cloud_settings, registry="myreg")
    headers = await bearer(http, creds)
    response = await call(http, "GET", REG, headers, "2026-11-01")
    assert response.status_code == 404
    assert error_code(response) == "ResourceNotFound"
    assert "x-ms-request-id" in response.headers
