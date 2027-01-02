"""Oracle Functions values: the checks on what a caller sends, the JSON of each object, and the ids.

A field this server cannot do (a VCN subnet, a trace, an archive build) is refused with a plain
sentence, never kept and ignored. Nothing from a client goes into SQL or a path: the ids are OCIDs
this server makes, and names are compared as text. The operations are in oracle_functions*.py.
"""

import json
import re
import secrets
from datetime import datetime
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute.tables_oracle_functions import (
    OracleFunction,
    OracleFunctionApp,
    OracleFunctionWork,
)
from app.cloud.containers.errors import ContainerError
from app.cloud.containers.spec import ENV_KEY_RE, MAX_ENV, MAX_ENV_VALUE, check_image

APP_OCID = "ocid1.fnapp.oc1.."
FUNCTION_OCID = "ocid1.fnfunc.oc1.."
WORK_OCID = "ocid1.fnworkrequest.oc1.."
COMPARTMENT_RE = re.compile(r"ocid1\.(compartment|tenancy)\.oc1\.\S{0,200}")
DIGEST_RE = re.compile(r"sha256:[0-9a-f]{64}")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Limits. The memory and timeout ranges are our checks, not the cloud's documented ones.
NAME_MAX = 255
MEMORY_MIN, MEMORY_MAX = 128, 4096
TIMEOUT_MIN, TIMEOUT_MAX = 1, 300
TAG_MAX = 64
TAG_KEY_MAX = 256
TAG_VALUE_MAX = 1024
DEFAULT_MEMORY = 128
DEFAULT_TIMEOUT = 30
INVOKE_MAX_BYTES = 6 * 1024 * 1024
INVOKE_INTENTS = ("httprequest", "cloudevent")
INVOKE_TYPES = ("sync", "detached")
INVALID_BODY = "The body is not a JSON object."
APP_FIELDS = {
    "compartmentId",
    "displayName",
    "config",
    "shape",
    "subnetIds",
    "networkSecurityGroupIds",
    "syslogUrl",
    "traceConfig",
    "logging",
    "freeformTags",
    "definedTags",
    "imagePolicyConfig",
    "securityAttributes",
}
FUNCTION_FIELDS = {
    "applicationId",
    "displayName",
    "sourceDetails",
    "memoryInMBs",
    "config",
    "timeoutInSeconds",
    "provisionedConcurrencyConfig",
    "detachedModeTimeoutInSeconds",
    "failureDestination",
    "successDestination",
    "traceConfig",
    "freeformTags",
    "definedTags",
}
# Fields the cloud accepts that this server does not build. Empty is accepted; anything else is
# refused.
APP_UNBUILT = {
    "subnetIds": (
        "Subnets in a virtual cloud network are not built on this server; leave subnetIds out."
    ),
    "networkSecurityGroupIds": (
        "Network security groups are not built on this server; leave them out."
    ),
    "syslogUrl": "Syslog shipping is not built on this server; leave syslogUrl out.",
    "logging": "Log shipping is not built on this server; leave logging out.",
    "securityAttributes": "Security attributes are not built on this server; leave them out.",
}
FUNCTION_UNBUILT = {
    "detachedModeTimeoutInSeconds": "Detached mode is not built on this server; leave it out.",
}


def invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def unbuilt(message: str) -> Refused:
    return Refused("MethodNotImplemented", message, 501)


def body_object(raw: bytes) -> dict[str, Any]:
    try:
        value = json.loads(raw or b"{}")
    except ValueError:
        raise invalid(INVALID_BODY) from None
    if not isinstance(value, dict):
        raise invalid(INVALID_BODY)
    return value


def unknown_fields(body: dict[str, Any], known: set[str], what: str) -> None:
    extra = sorted(set(body) - known)
    if extra:
        raise invalid(f"{extra[0]} is not a field of {what}.")


def new_id(prefix: str) -> str:
    return prefix + secrets.token_hex(16)


def stamp(when: datetime) -> str:
    """RFC 3339 in UTC with milliseconds, as the cloud writes times."""
    return when.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def text_of(value: object, key: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= NAME_MAX or CONTROL.search(value):
        raise invalid(
            f"{key} must be text of 1 to {NAME_MAX} characters, with no control characters."
        )
    return value


def compartment_of(value: object) -> str:
    if not isinstance(value, str) or not COMPARTMENT_RE.fullmatch(value):
        raise invalid("compartmentId must be a compartment or tenancy OCID.")
    return value


def whole(value: object, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid(f"{what} must be a whole number from {low} to {high}.")
    return value


def off(value: object, message: str) -> None:
    """A feature this server does not build: an empty value is accepted, anything else is
    refused."""
    if value not in (None, [], {}, False, ""):
        raise unbuilt(message)


def config_of(value: object) -> dict[str, str]:
    """Environment values of a function or application. The keys become container variables."""
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > MAX_ENV:
        raise invalid(f"config must be an object with at most {MAX_ENV} entries.")
    for key, item in value.items():
        if not isinstance(key, str) or not ENV_KEY_RE.fullmatch(key):
            raise invalid("A config key must be a plain variable name, such as MY_SETTING.")
        if not isinstance(item, str) or len(item) > MAX_ENV_VALUE or "\x00" in item:
            raise invalid(
                f"The config value of {key} must be text of at most {MAX_ENV_VALUE} characters."
            )
    return dict(value)


def freeform_of(value: object) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > TAG_MAX:
        raise invalid(f"freeformTags must be an object with at most {TAG_MAX} entries.")
    for key, item in value.items():
        if len(key) > TAG_KEY_MAX or not isinstance(item, str) or len(item) > TAG_VALUE_MAX:
            raise invalid("Each freeform tag is text, with a short key and value.")
    return dict(value)


def defined_of(value: object) -> dict[str, dict[str, Any]]:
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > TAG_MAX:
        raise invalid(f"definedTags must be an object with at most {TAG_MAX} namespaces.")
    for namespace, keys in value.items():
        if not isinstance(keys, dict) or not isinstance(namespace, str):
            raise invalid("Each defined tag namespace maps to an object of keys and values.")
        if len(json.dumps(keys)) > TAG_VALUE_MAX * TAG_MAX:
            raise invalid("definedTags is too large.")
    return value


def shape_of(value: object) -> str:
    if value in (None, "GENERIC_X86"):
        return "GENERIC_X86"
    if value in ("GENERIC_ARM", "GENERIC_X86_ARM"):
        raise unbuilt(
            "ARM shapes are not built on this server, which runs the host's own processor type."
        )
    raise invalid("shape must be GENERIC_X86 on this server.")


def switch_off(value: object, message: str) -> dict[str, bool]:
    """A switch such as traceConfig: off is kept, on is refused."""
    if value is None:
        return {"isEnabled": False}
    if not isinstance(value, dict):
        raise invalid("The switch must be an object.")
    if value.get("isEnabled"):
        raise unbuilt(message)
    return {"isEnabled": False}


def policy_of(value: object) -> dict[str, Any]:
    if value is None:
        return {"isPolicyEnabled": False, "keyDetails": []}
    if isinstance(value, dict) and not value.get("isPolicyEnabled") and not value.get("keyDetails"):
        return {"isPolicyEnabled": False, "keyDetails": []}
    raise unbuilt("Image signing policies are not built on this server.")


def application_fields(body: dict[str, Any]) -> dict[str, Any]:
    """The stored fields of an application from what the caller sent."""
    unknown_fields(body, APP_FIELDS, "an application")
    for key, message in APP_UNBUILT.items():
        off(body.get(key), message)
    return {
        "config": config_of(body.get("config")),
        "shape": shape_of(body.get("shape")),
        "imagePolicyConfig": policy_of(body.get("imagePolicyConfig")),
        "traceConfig": switch_off(
            body.get("traceConfig"), "Tracing is not built on this server; leave traceConfig off."
        ),
        "freeformTags": freeform_of(body.get("freeformTags")),
        "definedTags": defined_of(body.get("definedTags")),
    }


def function_fields(body: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    """The stored fields of a function. Absent fields keep the current value, or the default."""
    unknown_fields(body, FUNCTION_FIELDS, "a function")
    for key, message in FUNCTION_UNBUILT.items():
        off(body.get(key), message)
    base = dict(current or {})
    if "sourceDetails" not in body and "sourceDetails" not in base:
        raise invalid("sourceDetails is required.")
    out: dict[str, Any] = {}
    if "sourceDetails" in body:
        out["sourceDetails"] = source_of(body["sourceDetails"])
    out["memoryInMBs"] = whole(
        body.get("memoryInMBs", base.get("memoryInMBs", DEFAULT_MEMORY)),
        MEMORY_MIN,
        MEMORY_MAX,
        "memoryInMBs",
    )
    out["timeoutInSeconds"] = whole(
        body.get("timeoutInSeconds", base.get("timeoutInSeconds", DEFAULT_TIMEOUT)),
        TIMEOUT_MIN,
        TIMEOUT_MAX,
        "timeoutInSeconds",
    )
    out["config"] = config_of(body["config"]) if "config" in body else base.get("config", {})
    out["freeformTags"] = (
        freeform_of(body["freeformTags"])
        if "freeformTags" in body
        else base.get("freeformTags", {})
    )
    out["definedTags"] = (
        defined_of(body["definedTags"]) if "definedTags" in body else base.get("definedTags", {})
    )
    out["provisionedConcurrencyConfig"] = _no_concurrency(body.get("provisionedConcurrencyConfig"))
    out["failureDestination"] = _no_destination(body.get("failureDestination"), "failure")
    out["successDestination"] = _no_destination(body.get("successDestination"), "success")
    out["traceConfig"] = switch_off(
        body.get("traceConfig"), "Tracing is not built on this server; leave traceConfig off."
    )
    return out


def _no_concurrency(value: object) -> dict[str, str]:
    if value is None or (isinstance(value, dict) and value.get("strategy") in (None, "NONE")):
        return {"strategy": "NONE"}
    raise unbuilt("Provisioned concurrency is not built on this server; functions run on demand.")


def _no_destination(value: object, which: str) -> dict[str, str]:
    if value is None or (isinstance(value, dict) and value.get("kind") in (None, "NONE")):
        return {"kind": "NONE"}
    raise unbuilt(f"A {which} destination is not built on this server; leave it out.")


def source_of(value: object) -> dict[str, Any]:
    """Only a container image runs here. Pre-built functions and archives are refused by name."""
    if not isinstance(value, dict):
        raise invalid("sourceDetails must be an object.")
    kind = value.get("sourceType")
    if kind == "CONTAINER_IMAGE":
        image = value.get("image")
        try:
            check_image(image if isinstance(image, str) else "")
        except ContainerError as error:
            raise invalid(str(error)) from None
        digest = value.get("imageDigest")
        if digest is not None and not (isinstance(digest, str) and DIGEST_RE.fullmatch(digest)):
            raise invalid("imageDigest must be sha256 followed by 64 hex digits.")
        return {"sourceType": "CONTAINER_IMAGE", "image": image, "imageDigest": digest}
    if kind == "PRE_BUILT_FUNCTIONS":
        raise unbuilt(
            "Pre-built functions come from the cloud's catalogue, which this server does not have."
        )
    if kind == "ARCHIVE":
        raise unbuilt(
            "Archive functions need a build this server does not run; "
            "build an image and use CONTAINER_IMAGE."
        )
    raise invalid("sourceDetails.sourceType must be CONTAINER_IMAGE on this server.")


def app_json(row: OracleFunctionApp) -> dict[str, Any]:
    body = row.body
    return {
        "id": row.id,
        "compartmentId": row.compartment_id,
        "displayName": row.display_name,
        "lifecycleState": row.lifecycle_state,
        "timeCreated": stamp(row.time_created),
        "timeUpdated": stamp(row.time_updated),
        "config": body.get("config", {}),
        "shape": "GENERIC_X86",
        "subnetIds": [],
        "networkSecurityGroupIds": [],
        "syslogUrl": None,
        "traceConfig": body.get("traceConfig", {"isEnabled": False}),
        "logging": None,
        "imagePolicyConfig": body.get(
            "imagePolicyConfig", {"isPolicyEnabled": False, "keyDetails": []}
        ),
        "securityAttributes": {},
        "freeformTags": body.get("freeformTags", {}),
        "definedTags": body.get("definedTags", {}),
    }


def function_json(row: OracleFunction, endpoint: str) -> dict[str, Any]:
    body = row.body
    return {
        "id": row.id,
        "displayName": row.display_name,
        "lifecycleState": row.lifecycle_state,
        "applicationId": row.application_id,
        "compartmentId": body.get("compartmentId", ""),
        "sourceDetails": body.get("sourceDetails"),
        "shape": "GENERIC_X86",
        "memoryInMBs": body.get("memoryInMBs", DEFAULT_MEMORY),
        "config": body.get("config", {}),
        "timeoutInSeconds": body.get("timeoutInSeconds", DEFAULT_TIMEOUT),
        "provisionedConcurrencyConfig": body.get(
            "provisionedConcurrencyConfig", {"strategy": "NONE"}
        ),
        "detachedModeTimeoutInSeconds": None,
        "failureDestination": body.get("failureDestination", {"kind": "NONE"}),
        "successDestination": body.get("successDestination", {"kind": "NONE"}),
        "traceConfig": body.get("traceConfig", {"isEnabled": False}),
        "freeformTags": body.get("freeformTags", {}),
        "invokeEndpoint": endpoint,
        "definedTags": body.get("definedTags", {}),
        "timeCreated": stamp(row.time_created),
        "timeUpdated": stamp(row.time_updated),
    }


def work_json(row: OracleFunctionWork) -> dict[str, Any]:
    entity = "function" if "FUNCTION" in row.operation else "application"
    return {
        "id": row.id,
        "compartmentId": row.compartment_id,
        "operationType": row.operation,
        "status": row.status,
        "percentComplete": 100.0,
        "timeAccepted": stamp(row.time_accepted),
        "timeFinished": stamp(row.time_finished),
        "resources": [
            {"entityType": entity, "identifier": row.resource_id, "actionType": "CREATED"}
        ],
    }
