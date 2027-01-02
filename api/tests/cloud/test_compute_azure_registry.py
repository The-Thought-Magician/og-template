"""Azure Container Registry management: the body rules, the names, the sealed passwords and the
routes."""

import pytest
from pydantic import SecretStr

from app.cloud.call import Refused
from app.cloud.compute import azure_registry
from app.cloud.compute.azure_registry_spec import (
    check_name,
    clean_registry,
    credentials_json,
    new_passwords,
    seal,
    unseal,
)
from app.config import Settings


def stub_settings() -> Settings:
    return Settings.model_validate({"cloud_secret": SecretStr("k" * 40)})


def test_names_are_five_to_fifty_letters_and_digits() -> None:
    assert check_name("myreg1") == "myreg1"
    with pytest.raises(Refused):
        check_name("abcd")
    with pytest.raises(Refused):
        check_name("bad-name")


def test_a_registry_body_keeps_its_accepted_properties() -> None:
    clean = clean_registry(
        {
            "location": "eastus",
            "sku": {"name": "Standard"},
            "properties": {"adminUserEnabled": True},
        }
    )
    assert clean["sku"] == "Standard"
    assert clean["properties"]["adminUserEnabled"] is True
    assert clean["properties"]["publicNetworkAccess"] == "Enabled"


@pytest.mark.parametrize(
    "body",
    [
        {"location": "e", "identity": {}},
        {"location": "e", "sku": {"name": "Classic"}},
        {"location": "e", "sku": "Basic"},
        {"location": "e", "properties": {"networkRuleSet": {}}},
        {"location": "e", "properties": {"dataEndpointEnabled": True}},
        {"location": "e", "properties": {"publicNetworkAccess": "Maybe"}},
        {"location": "e", "properties": {"roleAssignmentMode": "Other"}},
        {"location": "e", "properties": {"networkRuleBypassOptions": "Everyone"}},
        {"location": "e", "bogus": 1},
    ],
)
def test_unbuilt_or_wrong_values_are_refused(body: dict[str, object]) -> None:
    with pytest.raises(Refused):
        clean_registry(body)


def test_passwords_are_sealed_and_open_again() -> None:
    settings = stub_settings()
    passwords = new_passwords()
    assert unseal(settings, seal(settings, passwords)) == passwords
    assert credentials_json("reg", passwords)["passwords"][1] == {
        "name": "password2",
        "value": passwords["password2"],
    }


def test_the_routes_split_subscription_group_and_rest() -> None:
    route = azure_registry.parse(
        "/subscriptions/s1/resourceGroups/g1/providers/Microsoft.ContainerRegistry/registries/r1"
    )
    assert route is not None
    assert (route.subscription, route.group, route.rest) == ("s1", "g1", ("registries", "r1"))
    ops = azure_registry.parse("/providers/Microsoft.ContainerRegistry/operations")
    assert ops is not None
    assert ops.subscription is None and ops.rest == ("operations",)
    assert not azure_registry.matches(
        "/subscriptions/s/resourceGroups/g/providers/Microsoft.App/containerApps/x", "", {}
    )
