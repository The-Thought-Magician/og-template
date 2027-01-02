"""Azure Container Registry management calls, through `azure_registry.answer` with the database: the
change of a registry in its own group, the refusal of a name held in another group, the location
that cannot change, the quota, the patch, the names a key may see, and the admin passwords that are
off. Only the ARM sign-in is stubbed."""

from types import SimpleNamespace

import pytest
from fastapi import FastAPI

from app.cloud.call import Call, Refused
from app.cloud.compute import azure_registry, azure_registry_calls
from app.cloud.compute.settings_azure_registry import AzureRegistrySettings
from app.config import Settings
from tests.cloud.test_compute_azure_registry_more import (  # noqa: F401 (the fixture is used by name)
    BASE,
    SUB,
    json_of,
    on,
    send,
)

REG = f"{BASE}/registries/myreg1"
RG2 = f"/subscriptions/{SUB}/resourceGroups/rg2/providers/Microsoft.ContainerRegistry/registries"


async def test_a_registry_put_again_in_its_group_is_changed_and_answered_with_200(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    created = await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    assert created.status_code == 201
    changed = await send(
        cloud, cloud_settings, "PUT", REG, {"location": "eastus", "sku": {"name": "Premium"}}
    )
    assert changed.status_code == 200
    assert json_of(changed)["sku"]["name"] == "Premium"


async def test_a_name_held_by_a_registry_in_another_group_is_refused_as_taken(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", f"{RG2}/myreg1", {"location": "eastus"})
    assert refused.value.code == "RegistryNameAlreadyExists"
    assert refused.value.status == 409


async def test_a_put_that_changes_the_location_of_a_registry_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PUT", REG, {"location": "westus"})
    assert refused.value.code == "InvalidRequestContent"


async def test_the_registry_count_is_capped_and_a_registry_over_it_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    azure_registry_calls.use_settings(
        AzureRegistrySettings(cloud_azure_registry=True, cloud_azure_registry_max=1)
    )
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as refused:
        await send(
            cloud, cloud_settings, "PUT", f"{BASE}/registries/myreg2", {"location": "eastus"}
        )
    assert refused.value.code == "QuotaExceeded"
    assert refused.value.status == 409


async def test_a_key_sees_only_the_registries_whose_names_its_prefix_allows(
    cloud: FastAPI, cloud_settings: Settings, on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})

    async def other_caller(call: Call) -> SimpleNamespace:
        return SimpleNamespace(key_id="other-key", registry_prefix="zzz")

    monkeypatch.setattr(azure_registry, "arm_caller", other_caller)
    listed = json_of(
        await send(
            cloud,
            cloud_settings,
            "GET",
            f"/subscriptions/{SUB}/resourceGroups/rg1/providers/Microsoft.ContainerRegistry/registries",
        )
    )
    assert listed == {"value": []}
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "GET", REG)
    assert refused.value.code == "ResourceNotFound"


async def test_a_registry_is_patched_only_in_the_fields_a_patch_may_change(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus", "tags": {"a": "1"}})
    patched = json_of(await send(cloud, cloud_settings, "PATCH", REG, {"tags": {"b": "2"}}))
    assert patched["tags"] == {"b": "2"}
    assert patched["sku"]["name"] == "Basic"
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "PATCH", REG, {"identity": {}})
    assert refused.value.code == "InvalidRequestContent"


async def test_a_patch_of_the_properties_keeps_the_ones_it_does_not_name(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(
        cloud,
        cloud_settings,
        "PUT",
        REG,
        {"location": "eastus", "properties": {"anonymousPullEnabled": True}},
    )
    patched = json_of(
        await send(cloud, cloud_settings, "PATCH", REG, {"properties": {"adminUserEnabled": True}})
    )
    assert patched["properties"]["adminUserEnabled"] is True
    assert patched["properties"]["anonymousPullEnabled"] is True


async def test_a_name_check_with_the_wrong_type_or_a_name_that_is_not_text_is_refused(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    check = f"/subscriptions/{SUB}/providers/Microsoft.ContainerRegistry/checkNameAvailability"
    with pytest.raises(Refused) as wrong_type:
        await send(cloud, cloud_settings, "POST", check, {"name": "myreg1", "type": "Other/x"})
    assert wrong_type.value.code == "InvalidRequestContent"
    with pytest.raises(Refused) as not_text:
        await send(
            cloud,
            cloud_settings,
            "POST",
            check,
            {"name": 5, "type": "Microsoft.ContainerRegistry/registries"},
        )
    assert not_text.value.message == "The name is text."


async def test_the_admin_passwords_are_refused_while_the_admin_user_is_off(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(cloud, cloud_settings, "PUT", REG, {"location": "eastus"})
    with pytest.raises(Refused) as listed:
        await send(cloud, cloud_settings, "POST", f"{REG}/listCredentials")
    assert listed.value.code == "AdminUserDisabled"
    with pytest.raises(Refused) as regenerated:
        await send(
            cloud, cloud_settings, "POST", f"{REG}/regenerateCredential", {"name": "password"}
        )
    assert regenerated.value.code == "AdminUserDisabled"


async def test_a_password_can_only_be_regenerated_by_one_of_its_two_names(
    cloud: FastAPI, cloud_settings: Settings, on: None
) -> None:
    await send(
        cloud,
        cloud_settings,
        "PUT",
        REG,
        {"location": "eastus", "properties": {"adminUserEnabled": True}},
    )
    with pytest.raises(Refused) as refused:
        await send(cloud, cloud_settings, "POST", f"{REG}/regenerateCredential", {"name": "root"})
    assert refused.value.code == "InvalidRequestContent"
    assert refused.value.status == 400
