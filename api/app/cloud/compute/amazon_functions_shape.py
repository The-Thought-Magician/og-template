"""The answers of the Lambda calls: a function's configuration, an alias, and the lists of them.

Field names are the model's (app/... service-2.json of Lambda). Times are ISO text, as Lambda sends
them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.cloud.compute.amazon_functions_common import b64_sha256, function_arn, iso
from app.cloud.compute.settings_compute import ComputeSettings


def configuration(
    settings: ComputeSettings,
    region: str,
    name: str,
    config: dict[str, Any],
    *,
    version: str,
    sha256: str,
    size: int,
    revision: str,
    when: datetime,
) -> dict[str, Any]:
    """Lambda's FunctionConfiguration for one version of a function, with the ARN and size of each
    layer it uses."""
    arn = function_arn(settings, region, name, version)
    out: dict[str, Any] = {
        "FunctionName": name,
        "FunctionArn": arn,
        "Role": config["role"],
        "Description": config["description"],
        "Timeout": config["timeout_s"],
        "MemorySize": config["memory_mb"],
        "LastModified": iso(when),
        "CodeSha256": b64_sha256(sha256),
        "CodeSize": size,
        "Version": version,
        "Environment": {"Variables": dict(config["env"])} if config["env"] else {},
        "RevisionId": revision,
        "State": "Active",
        "LastUpdateStatus": "Successful",
        "PackageType": config["package"],
        "Architectures": [config["arch"]],
        "EphemeralStorage": {"Size": config["ephemeral_mb"]},
        "TracingConfig": {"Mode": "PassThrough"},
        "Layers": [
            {"Arn": item["arn"], "CodeSize": item["size"]} for item in config.get("layers") or []
        ],
    }
    if config["package"] == "Zip":
        out["Runtime"] = config["runtime"]
        out["Handler"] = config["handler"]
    return out


def alias(settings: ComputeSettings, region: str, name: str, row: Any) -> dict[str, Any]:
    """Lambda's AliasConfiguration, with its routing weights when there are any."""
    out: dict[str, Any] = {
        "AliasArn": function_arn(settings, region, name, row.name),
        "Name": row.name,
        "FunctionVersion": row.version,
        "Description": row.description,
        "RevisionId": row.revision,
    }
    if row.routing:
        out["RoutingConfig"] = {"AdditionalVersionWeights": dict(row.routing)}
    return out


def code_location(config: dict[str, Any]) -> dict[str, Any]:
    """Lambda's FunctionCodeLocation. No download link is given: the code is read through the
    cloud's calls only."""
    out: dict[str, Any] = {"RepositoryType": "ourcloud"}
    if config["package"] == "Image":
        out["ImageUri"] = config.get("image_uri") or ""
        out["ResolvedImageUri"] = config.get("image_uri") or ""
    return out
