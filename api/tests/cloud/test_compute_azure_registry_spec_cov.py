"""Azure Container Registry body rules: the read-only fields a body may carry, and the values of the
properties that a registry takes from a choice of two or three. Pure rules, no database."""

import pytest

from app.cloud.call import Refused
from app.cloud.compute.azure_registry_spec import check_name, clean_registry


def test_the_read_only_fields_of_a_registry_body_are_dropped_not_refused() -> None:
    clean = clean_registry(
        {
            "location": "eastus",
            "id": "/subscriptions/x",
            "name": "myreg1",
            "type": "Microsoft.ContainerRegistry/registries",
            "systemData": {"createdBy": "someone"},
        }
    )
    assert clean["location"] == "eastus"
    assert clean["sku"] == "Basic"
    assert clean["tags"] == {}


def test_the_enabled_or_disabled_properties_keep_the_value_that_is_sent() -> None:
    clean = clean_registry(
        {
            "location": "eastus",
            "properties": {"publicNetworkAccess": "Disabled", "zoneRedundancy": "Enabled"},
        }
    )
    assert clean["properties"]["publicNetworkAccess"] == "Disabled"
    assert clean["properties"]["zoneRedundancy"] == "Enabled"


def test_the_bypass_options_and_the_role_mode_keep_the_value_that_is_sent() -> None:
    clean = clean_registry(
        {
            "location": "eastus",
            "properties": {
                "networkRuleBypassOptions": "None",
                "roleAssignmentMode": "AbacRepositoryPermissions",
            },
        }
    )
    assert clean["properties"]["networkRuleBypassOptions"] == "None"
    assert clean["properties"]["roleAssignmentMode"] == "AbacRepositoryPermissions"


@pytest.mark.parametrize(
    "properties",
    [
        {"networkRuleBypassOptions": "Everyone"},
        {"roleAssignmentMode": "Other"},
        {"publicNetworkAccess": "Maybe"},
    ],
)
def test_a_property_with_a_value_azure_does_not_name_is_refused(properties: dict[str, str]) -> None:
    with pytest.raises(Refused) as refused:
        clean_registry({"location": "eastus", "properties": properties})
    assert refused.value.status == 400


def test_a_registry_name_is_five_to_fifty_letters_and_digits() -> None:
    assert check_name("abcde") == "abcde"
    with pytest.raises(Refused):
        check_name("a" * 51)
