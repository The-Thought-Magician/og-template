"""Azure Container Registry: the rules of a registry body, its JSON as Azure Resource Manager shows
it, and the sealing of
its two admin passwords. A property this machine does not build is refused by name, never stored and
ignored.
"""

import json
import re
import secrets
from typing import Any

from app.cloud import auth
from app.cloud.call import Refused
from app.cloud.compute.azure_containers_arm import only_keys, plain_bool, plain_string, tags_of
from app.cloud.compute.tables_azure_registry import CloudAcrRegistry
from app.config import Settings

PROVIDER = "Microsoft.ContainerRegistry"
KIND = "registries"
TYPE = f"{PROVIDER}/{KIND}"
API_VERSION = "2026-11-01"
SKUS = frozenset({"Basic", "Standard", "Premium"})
NAME = re.compile(r"[a-zA-Z0-9]{5,50}")
ENABLED = frozenset({"Enabled", "Disabled"})
BYPASS = frozenset({"AzureServices", "None"})
ROLE_MODES = frozenset({"AbacRepositoryPermissions", "LegacyRegistryPermissions"})
TOP_KEYS = frozenset({"location", "sku", "tags", "properties"})
PROPERTY_KEYS = frozenset(
    {
        "adminUserEnabled",
        "publicNetworkAccess",
        "anonymousPullEnabled",
        "zoneRedundancy",
        "networkRuleBypassOptions",
        "networkRuleBypassAllowedForTasks",
        "roleAssignmentMode",
        "dataEndpointEnabled",
    }
)
# Properties that need a feature this machine does not have: a key, an identity, a network rule or a
# policy.
LATER_KEYS = {
    "identity": "Managed identities",
    "encryption": "Customer-managed encryption keys",
    "networkRuleSet": "Network rules",
    "policies": "Retention, quarantine, trust and export policies",
    "regionalEndpoints": "Regional endpoints",
    "endpointProtocol": "The endpoint protocol setting",
}
# Read-only in Azure: ignored on a write, as Azure ignores them, so they are dropped rather than
# refused.
READ_ONLY = frozenset({"id", "name", "type", "systemData"})
CREDENTIAL_NAMES = ("password", "password2")


def check_name(value: str) -> str:
    if not NAME.fullmatch(value):
        raise Refused(
            "InvalidRequestContent", "A registry name is 5 to 50 letters and digits.", 400
        )
    return value


def clean_registry(body: dict[str, Any]) -> dict[str, Any]:
    """Checks a registry body. Returns the location, the SKU, the tags and the accepted properties,
    as stored."""
    for key in body:
        if key in READ_ONLY:
            continue
        if key in LATER_KEYS:
            raise Refused("NotSupported", f"{LATER_KEYS[key]} are not built on this machine.", 400)
        if key not in TOP_KEYS:
            raise Refused(
                "InvalidRequestContent", f'"{str(key)[:40]}" is not built on this machine.', 400
            )
    location = plain_string(body.get("location"), "The location", 64)
    sku = body.get("sku", {})
    if not isinstance(sku, dict):
        raise Refused("InvalidRequestContent", "The SKU is an object with a name.", 400)
    sku_name = sku.get("name", "Basic")
    if sku_name not in SKUS:
        raise Refused(
            "InvalidRequestContent",
            "The SKU is Basic, Standard or Premium; Classic is retired and not built.",
            400,
        )
    props = body.get("properties", {}) or {}
    only_keys(props, PROPERTY_KEYS | frozenset(LATER_KEYS), "The properties")
    for key in props:
        if key in LATER_KEYS:
            raise Refused("NotSupported", f"{LATER_KEYS[key]} are not built on this machine.", 400)
    return {
        "location": location,
        "sku": sku_name,
        "tags": tags_of(body.get("tags")),
        "properties": _properties(props),
    }


def _properties(props: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {
        "adminUserEnabled": False,
        "publicNetworkAccess": "Enabled",
        "anonymousPullEnabled": False,
        "zoneRedundancy": "Disabled",
        "networkRuleBypassOptions": "AzureServices",
        "networkRuleBypassAllowedForTasks": False,
        "roleAssignmentMode": "LegacyRegistryPermissions",
        "dataEndpointEnabled": False,
    }
    for key in (
        "adminUserEnabled",
        "anonymousPullEnabled",
        "networkRuleBypassAllowedForTasks",
        "dataEndpointEnabled",
    ):
        if key in props:
            out[key] = plain_bool(props[key], key)
    if out["dataEndpointEnabled"]:
        raise Refused(
            "NotSupported", "Dedicated data endpoints are not built on this machine.", 400
        )
    for key, allowed in (("publicNetworkAccess", ENABLED), ("zoneRedundancy", ENABLED)):
        if key in props:
            if props[key] not in allowed:
                raise Refused("InvalidRequestContent", f"{key} is Enabled or Disabled.", 400)
            out[key] = props[key]
    if "networkRuleBypassOptions" in props:
        if props["networkRuleBypassOptions"] not in BYPASS:
            raise Refused(
                "InvalidRequestContent", "networkRuleBypassOptions is AzureServices or None.", 400
            )
        out["networkRuleBypassOptions"] = props["networkRuleBypassOptions"]
    if "roleAssignmentMode" in props:
        if props["roleAssignmentMode"] not in ROLE_MODES:
            raise Refused(
                "InvalidRequestContent",
                "roleAssignmentMode is one of the two modes Azure names.",
                400,
            )
        out["roleAssignmentMode"] = props["roleAssignmentMode"]
    return out


def registry_json(row: CloudAcrRegistry, subscription: str, settings: Any) -> dict[str, Any]:
    """The registry as Azure Resource Manager shows it. The login server is this machine's own
    address."""
    rid = (
        f"/subscriptions/{subscription}/resourceGroups/{row.resource_group}/providers/{PROVIDER}"
        f"/{KIND}/{row.name}"
    )
    props = {
        **row.body,
        "loginServer": settings.cloud_azure_registry_host,
        "creationDate": row.created_at.isoformat() if row.created_at else "",
        "provisioningState": "Succeeded",
    }
    return {
        "id": rid,
        "name": row.name,
        "type": TYPE,
        "location": row.location,
        "tags": row.tags,
        "sku": {"name": row.sku, "tier": row.sku},
        "properties": props,
    }


def new_passwords() -> dict[str, str]:
    """Two new admin passwords, as Azure keeps two so one can be changed while the other is in
    use."""
    return {name: secrets.token_urlsafe(24) for name in CREDENTIAL_NAMES}


def seal(settings: Settings, passwords: dict[str, str]) -> str:
    return auth.box(auth.server_secret(settings)).encrypt(json.dumps(passwords).encode()).decode()


def unseal(settings: Settings, sealed: str) -> dict[str, str]:
    loaded = json.loads(auth.box(auth.server_secret(settings)).decrypt(sealed.encode()))
    return {str(name): str(value) for name, value in loaded.items()}


def credentials_json(name: str, passwords: dict[str, str]) -> dict[str, Any]:
    return {
        "username": name,
        "passwords": [{"name": key, "value": passwords[key]} for key in CREDENTIAL_NAMES],
    }
