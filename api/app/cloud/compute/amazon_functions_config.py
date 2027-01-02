"""What a function's settings may be: checked when a function is made or changed, before anything is
stored.

A setting this machine does not run is refused with the cloud's error and a plain sentence, never
kept and ignored.
"""

from __future__ import annotations

import re
from typing import Any

from app.cloud.compute.amazon_functions_common import (
    EPHEMERAL_MAX,
    EPHEMERAL_MIN,
    HANDLER,
    MEMORY_MIN,
    ROLE_ARN,
    TIMEOUT_MAX,
    TIMEOUT_MIN,
    env_vars,
    int_param,
    invalid,
    refuse_feature,
    refuse_present,
    string_param,
)
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.containers import ContainerError
from app.cloud.containers.spec import check_image

# Settings that have no meaning on one machine: a network, a queue, a key, a layer, a durable run.
REFUSED = (
    "VpcConfig",
    "KMSKeyArn",
    "FileSystemConfigs",
    "CodeSigningConfigArn",
    "ImageConfig",
    "LoggingConfig",
    "CapacityProviderConfig",
    "DurableConfig",
    "RuntimeConfig",
    "AcceleratorConfig",
    "TenancyConfig",
)
# Code from a bucket is not read on this machine: the zip is sent in the call.
BUCKET_KEYS = ("S3Bucket", "S3Key", "S3ObjectVersion", "S3ObjectStorageMode", "SourceKMSKeyArn")
X86 = "x86_64"
SQS_ARN = re.compile(r"arn:aws:sqs:[a-z0-9-]+:\d{12}:[A-Za-z0-9_-]{1,80}")


def refuse_settings(params: dict[str, Any]) -> None:
    """The settings of a create or update that this machine cannot run."""
    refuse_present(params, REFUSED)
    snap = params.get("SnapStart")
    if isinstance(snap, dict) and snap.get("ApplyOn") not in (None, "None"):
        raise refuse_feature("SnapStart")
    tracing = params.get("TracingConfig")
    if isinstance(tracing, dict) and tracing.get("Mode") not in (None, "PassThrough"):
        raise refuse_feature("X-Ray tracing")


def dead_letter_arn(value: Any) -> str | None:
    """The dead letter queue of a function: an SQS queue ARN, or None for no dead letter queue."""
    if value in (None, {}):
        return None
    target = value.get("TargetArn") if isinstance(value, dict) else None
    if not isinstance(target, str) or not SQS_ARN.fullmatch(target):
        raise invalid(
            "DeadLetterConfig TargetArn is an SQS queue ARN, such as "
            "arn:aws:sqs:region:000000000000:name."
        )
    return target


def code_of(code: Any, package: str) -> tuple[str | None, str | None]:
    """The code of a call: (the zip as sent, None) for a zip, or (None, the image reference) for an
    image."""
    if not isinstance(code, dict):
        raise invalid("Code is required: a ZipFile, or an ImageUri for an image function.")
    if any(code.get(key) is not None for key in BUCKET_KEYS):
        raise refuse_feature("Code read from a bucket")
    zipped, image = code.get("ZipFile"), code.get("ImageUri")
    if zipped is not None and image is not None:
        raise invalid("Send either ZipFile or ImageUri, not both.")
    if package == "Image":
        if zipped is not None or image is None:
            raise invalid("An image function takes an ImageUri, and no ZipFile.")
        if not isinstance(image, str):
            raise invalid("ImageUri is text.")
        try:
            check_image(image)
        except ContainerError as error:
            raise invalid(error.message) from None
        return None, image
    if image is not None:
        raise invalid("An ImageUri needs PackageType Image.")
    if zipped is None:
        raise invalid("ZipFile is required for a zip function.")
    return zipped, None


def _runtime(value: str, settings: ComputeSettings) -> str:
    if value not in settings.functions_base_images:
        raise invalid(
            f"This machine has no base image for the runtime {value}: set FUNCTIONS_BASE_IMAGES "
            f"for it."
        )
    return value


def _memory(value: int | None, settings: ComputeSettings, current: int) -> int:
    memory = current if value is None else value
    if not MEMORY_MIN <= memory <= settings.functions_max_memory_mb:
        raise invalid(
            f"Memory of a function on this machine is from {MEMORY_MIN} to "
            f"{settings.functions_max_memory_mb} MB."
        )
    return memory


def _timeout(value: int | None, settings: ComputeSettings, current: int) -> int:
    timeout = current if value is None else value
    top = min(TIMEOUT_MAX, settings.functions_max_timeout_s)
    if not TIMEOUT_MIN <= timeout <= top:
        raise invalid(
            f"Timeout of a function on this machine is from {TIMEOUT_MIN} to {top} seconds."
        )
    return timeout


def _ephemeral(params: dict[str, Any], current: int) -> int:
    storage = params.get("EphemeralStorage")
    if storage is None:
        return current
    if not isinstance(storage, dict):
        raise invalid("EphemeralStorage is an object with a Size.")
    size = int_param(storage, "Size", EPHEMERAL_MIN, EPHEMERAL_MAX)
    return current if size is None else size


def _architecture(params: dict[str, Any]) -> str:
    arches = params.get("Architectures")
    if arches is None:
        return X86
    if not isinstance(arches, list) or len(arches) != 1:
        raise invalid("Architectures is one name in a list.")
    if arches[0] != X86:
        raise refuse_feature("Functions for arm64")
    return X86


def new_config(params: dict[str, Any], settings: ComputeSettings) -> dict[str, Any]:
    """The settings of a new function. Runtime and handler are needed for a zip, and none are for an
    image."""
    refuse_settings(params)
    package = params.get("PackageType") or "Zip"
    if package not in ("Zip", "Image"):
        raise invalid("PackageType is Zip or Image.")
    role = string_param(params, "Role", required=True, high=10000)
    if role is None or not ROLE_ARN.fullmatch(role):
        raise invalid("Role is an IAM role ARN, such as arn:aws:iam::000000000000:role/name.")
    description = string_param(params, "Description", high=256) or ""
    runtime: str | None = None
    handler: str | None = None
    if package == "Zip":
        raw_runtime = string_param(params, "Runtime", required=True, high=64)
        runtime = _runtime(raw_runtime or "", settings)
        raw_handler = string_param(params, "Handler", required=True, high=128)
        if raw_handler is None or not HANDLER.fullmatch(raw_handler):
            raise invalid("Handler is text with no space in it, 128 characters at most.")
        handler = raw_handler
    elif params.get("Runtime") is not None or params.get("Handler") is not None:
        raise invalid("An image function takes no Runtime or Handler.")
    return {
        "runtime": runtime,
        "handler": handler,
        "role": role,
        "description": description,
        "memory_mb": _memory(int_param(params, "MemorySize", 1, 10240), settings, 128),
        "timeout_s": _timeout(int_param(params, "Timeout", 1, 900), settings, 3),
        "ephemeral_mb": _ephemeral(params, 512),
        "arch": _architecture(params),
        "package": package,
        "env": env_vars(params.get("Environment")),
        "dead_letter": dead_letter_arn(params.get("DeadLetterConfig")),
    }


def updated_config(
    old: dict[str, Any], params: dict[str, Any], settings: ComputeSettings
) -> dict[str, Any]:
    """The settings after an update: each setting the call names changes, and the others stay."""
    refuse_settings(params)
    new = dict(old)
    if params.get("Runtime") is not None:
        if old["package"] != "Zip":
            raise invalid("An image function takes no Runtime.")
        new["runtime"] = _runtime(str(params["Runtime"]), settings)
    if params.get("Handler") is not None:
        if old["package"] != "Zip":
            raise invalid("An image function takes no Handler.")
        handler = string_param(params, "Handler", high=128)
        if handler is None or not HANDLER.fullmatch(handler):
            raise invalid("Handler is text with no space in it, 128 characters at most.")
        new["handler"] = handler
    if params.get("Role") is not None:
        role = string_param(params, "Role", high=10000)
        if role is None or not ROLE_ARN.fullmatch(role):
            raise invalid("Role is an IAM role ARN, such as arn:aws:iam::000000000000:role/name.")
        new["role"] = role
    if params.get("Description") is not None:
        new["description"] = string_param(params, "Description", high=256) or ""
    new["memory_mb"] = _memory(
        int_param(params, "MemorySize", 1, 10240), settings, old["memory_mb"]
    )
    new["timeout_s"] = _timeout(int_param(params, "Timeout", 1, 900), settings, old["timeout_s"])
    new["ephemeral_mb"] = _ephemeral(params, old["ephemeral_mb"])
    if "Environment" in params:
        new["env"] = env_vars(params.get("Environment"))
    if "DeadLetterConfig" in params:
        new["dead_letter"] = dead_letter_arn(params.get("DeadLetterConfig"))
    return new


def image_base(config: dict[str, Any], settings: ComputeSettings) -> str:
    """The base image a zip function is built on, for its runtime."""
    runtime = config.get("runtime")
    if runtime not in settings.functions_base_images:
        raise invalid(
            f"This machine has no base image for the runtime {runtime}: set FUNCTIONS_BASE_IMAGES "
            f"for it."
        )
    return settings.functions_base_images[runtime]
