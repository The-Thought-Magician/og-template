"""Lambda layers: a zip of files that is unpacked into /opt of a function's box, beside its own
code.

A layer version is published, read, listed and removed. A function names the versions it uses by
ARN, and
each is checked when the function is made or changed. The zip of a layer is kept in the database,
and it
stays when the version is removed, so a function that uses it still runs.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.compute import amazon_functions_code as code_files
from app.cloud.compute.access import may_use
from app.cloud.compute.amazon_functions_common import (
    Ask,
    Reply,
    b64_sha256,
    check_key,
    invalid,
    iso,
    not_found,
    page,
    refuse_feature,
)
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_amazon_lambda import CloudLayer, CloudLayerVersion

# Lambda's limits: a layer name is 1 to 140 characters, and a function uses at most 5 layers.
LAYER_NAME = re.compile(r"[a-zA-Z0-9_-]{1,140}")
LAYER_ARN = re.compile(
    r"arn:aws:lambda:([a-z0-9-]+):(\d{12}):layer:([a-zA-Z0-9_-]{1,140})(?::(\d+))?"
)
RUNTIME = re.compile(r"[a-z0-9][a-z0-9.\-]{0,63}")
ARCHITECTURES = ("x86_64", "arm64")
MAX_LAYERS = 5
MAX_RUNTIMES = 15
MAX_LICENSE = 512
MAX_DESCRIPTION = 256
BUCKET_KEYS = ("S3Bucket", "S3Key", "S3ObjectVersion", "S3ObjectStorageMode")


def layer_arn(settings: ComputeSettings, region: str, name: str) -> str:
    return f"arn:aws:lambda:{region}:{settings.functions_account_id}:layer:{name}"


def version_arn(settings: ComputeSettings, region: str, name: str, number: int) -> str:
    return f"{layer_arn(settings, region, name)}:{number}"


def _split(text: str) -> tuple[str, str, str, int | None]:
    """The region, account, name and number of a layer ARN. A name that is not an ARN is refused by
    the callers."""
    found = LAYER_ARN.fullmatch(text)
    if found is None:
        raise invalid(f"Layer version {text} does not exist.")
    number = int(found.group(4)) if found.group(4) else None
    return found.group(1), found.group(2), found.group(3), number


def _check_name(name: str) -> str:
    if not LAYER_NAME.fullmatch(name):
        raise invalid("The layer name is not in a form this machine accepts.")
    return name


def layer_ref(raw: str, settings: ComputeSettings, region: str) -> tuple[str, int | None]:
    """A layer given by name, or by ARN with an optional version: returns (name, number or None).

    An ARN of another region or account is a layer that does not exist here.
    """
    text = unquote(raw)
    if not text.startswith("arn:"):
        return _check_name(text), None
    found = LAYER_ARN.fullmatch(text)
    if found is None or found.group(1) != region or found.group(2) != settings.functions_account_id:
        raise not_found(f"Layer not found: {text}")
    return found.group(3), int(found.group(4)) if found.group(4) else None


def parse_version(raw: str, settings: ComputeSettings, region: str) -> tuple[str, int]:
    """A layer version given by ARN, of this region and account: returns (name, number)."""
    text = unquote(raw)
    found_region, account, name, number = _split(text)
    if found_region != region or account != settings.functions_account_id or number is None:
        raise invalid(f"Layer version {text} does not exist.")
    return name, number


def _version_number(raw: str | None) -> int:
    if raw is None or not raw.isdigit() or int(raw) < 1:
        raise invalid("VersionNumber is a whole number from 1 up.")
    return int(raw)


def _string_list(value: Any, what: str, limit: int) -> list[str]:
    if value is None:
        return []
    if (
        not isinstance(value, list)
        or len(value) > limit
        or not all(isinstance(item, str) for item in value)
    ):
        raise invalid(f"{what} is a list of at most {limit} text values.")
    return list(value)


def _runtimes(value: Any) -> list[str]:
    items = _string_list(value, "CompatibleRuntimes", MAX_RUNTIMES)
    if any(not RUNTIME.fullmatch(item) for item in items):
        raise invalid("A compatible runtime name is not in a form this machine accepts.")
    return items


def _architectures(value: Any) -> list[str]:
    items = _string_list(value, "CompatibleArchitectures", len(ARCHITECTURES))
    if any(item not in ARCHITECTURES for item in items):
        raise invalid("CompatibleArchitectures is x86_64 or arm64.")
    return items


def _text(value: Any, what: str, limit: int) -> str:
    if value is None:
        return ""
    if not isinstance(value, str) or len(value) > limit:
        raise invalid(f"{what} is text of at most {limit} characters.")
    return value


async def _layer(session: AsyncSession, name: str, *, lock: bool = False) -> CloudLayer | None:
    query = select(CloudLayer).where(CloudLayer.name == name)
    return await session.scalar(query.with_for_update() if lock else query)


async def version_row(
    session: AsyncSession, name: str, number: int, *, keep_removed: bool = False
) -> CloudLayerVersion | None:
    """One version of a layer. A removed version is hidden, unless `keep_removed` is set for a
    function that uses it."""
    query = (
        select(CloudLayerVersion)
        .join(CloudLayer, CloudLayer.id == CloudLayerVersion.layer_id)
        .where(CloudLayer.name == name, CloudLayerVersion.number == number)
    )
    if not keep_removed:
        query = query.where(CloudLayerVersion.removed.is_(False))
    return await session.scalar(query)


def _item(
    settings: ComputeSettings, region: str, name: str, row: CloudLayerVersion
) -> dict[str, Any]:
    """The fields Lambda gives for one version in a list, and in the answer to a publish or a
    read."""
    out: dict[str, Any] = {
        "LayerVersionArn": version_arn(settings, region, name, row.number),
        "Version": row.number,
        "CreatedDate": iso(row.created_at),
    }
    if row.description:
        out["Description"] = row.description
    if row.runtimes:
        out["CompatibleRuntimes"] = list(row.runtimes)
    if row.architectures:
        out["CompatibleArchitectures"] = list(row.architectures)
    if row.license_info:
        out["LicenseInfo"] = row.license_info
    return out


def version_body(
    settings: ComputeSettings, region: str, name: str, row: CloudLayerVersion
) -> dict[str, Any]:
    """The answer to a publish or a read: the version's fields, its layer ARN and its content's hash
    and size.

    No download location is given: the zip is read through the cloud's calls only.
    """
    out = _item(settings, region, name, row)
    out["LayerArn"] = layer_arn(settings, region, name)
    out["Content"] = {"CodeSha256": b64_sha256(row.code_sha256), "CodeSize": row.code_size}
    return out


def _matches(row: CloudLayerVersion, query: dict[str, str]) -> bool:
    """The filters of a list: a runtime or an architecture the version says it is compatible
    with."""
    runtime = query.get("CompatibleRuntime")
    arch = query.get("CompatibleArchitecture")
    if runtime and runtime not in row.runtimes:
        return False
    return not (arch and arch not in row.architectures)


async def publish_layer_version(ask: Ask) -> Reply:
    """PublishLayerVersion: a new version of the layer, numbered after the last one. The zip is
    checked first."""
    name, number = layer_ref(ask.path["LayerName"], ask.settings, ask.region)
    if number is not None:
        raise invalid("LayerName is a name, not a version ARN, when publishing.")
    check_key(ask.caller, name)
    params = ask.params
    content = params.get("Content")
    if not isinstance(content, dict):
        raise invalid("Content is the zip of the layer, as ZipFile.")
    if any(key in content for key in BUCKET_KEYS):
        raise refuse_feature("Code read from a bucket")
    code = code_files.decode(content.get("ZipFile"), ask.settings.functions_max_code_mb)
    archive, _ = code_files.open_zip(code.data, ask.settings.functions_max_unzipped_mb)
    archive.close()
    layer = await _layer(ask.session, name, lock=True)
    if layer is None:
        layer = CloudLayer(name=name, created_at=ask.now)
        ask.session.add(layer)
        await ask.session.flush()
    last = await ask.session.scalar(
        select(func.max(CloudLayerVersion.number)).where(CloudLayerVersion.layer_id == layer.id)
    )
    row = CloudLayerVersion(
        layer_id=layer.id,
        number=(last or 0) + 1,
        description=_text(params.get("Description"), "Description", MAX_DESCRIPTION),
        code=code.data,
        code_sha256=code.sha256,
        code_size=code.size,
        runtimes=_runtimes(params.get("CompatibleRuntimes")),
        architectures=_architectures(params.get("CompatibleArchitectures")),
        license_info=_text(params.get("LicenseInfo"), "LicenseInfo", MAX_LICENSE),
        created_at=ask.now,
    )
    ask.session.add(row)
    await ask.session.flush()
    return Reply(status=201, body=version_body(ask.settings, ask.region, name, row))


async def get_layer_version(ask: Ask) -> Reply:
    name, _ = layer_ref(ask.path["LayerName"], ask.settings, ask.region)
    check_key(ask.caller, name)
    row = await version_row(ask.session, name, _version_number(ask.path.get("VersionNumber")))
    if row is None:
        raise not_found("The resource you requested does not exist.")
    return Reply(body=version_body(ask.settings, ask.region, name, row))


async def get_layer_version_by_arn(ask: Ask) -> Reply:
    raw = ask.query.get("Arn", "")
    if not raw:
        raise invalid("Arn is the ARN of a layer version.")
    name, number = parse_version(raw, ask.settings, ask.region)
    check_key(ask.caller, name)
    row = await version_row(ask.session, name, number)
    if row is None:
        raise not_found("The resource you requested does not exist.")
    return Reply(body=version_body(ask.settings, ask.region, name, row))


async def list_layer_versions(ask: Ask) -> Reply:
    name, _ = layer_ref(ask.path["LayerName"], ask.settings, ask.region)
    check_key(ask.caller, name)
    layer = await _layer(ask.session, name)
    if layer is None:
        raise not_found("The resource you requested does not exist.")
    rows = (
        await ask.session.scalars(
            select(CloudLayerVersion)
            .where(CloudLayerVersion.layer_id == layer.id, CloudLayerVersion.removed.is_(False))
            .order_by(CloudLayerVersion.number.desc())
        )
    ).all()
    shown = [row for row in rows if _matches(row, ask.query)]
    chunk, marker = page(shown, ask.query, lambda row: str(row.number))
    body: dict[str, Any] = {
        "LayerVersions": [_item(ask.settings, ask.region, name, row) for row in chunk]
    }
    if marker:
        body["NextMarker"] = marker
    return Reply(body=body)


async def list_layers(ask: Ask) -> Reply:
    """The layers a key may see, each with its newest version that matches the filters. A layer with
    none that matches is left out."""
    layers = (await ask.session.scalars(select(CloudLayer).order_by(CloudLayer.name))).all()
    found: list[tuple[CloudLayer, CloudLayerVersion]] = []
    for layer in layers:
        if not may_use(ask.caller.function_prefix, layer.name):
            continue
        rows = (
            await ask.session.scalars(
                select(CloudLayerVersion)
                .where(CloudLayerVersion.layer_id == layer.id, CloudLayerVersion.removed.is_(False))
                .order_by(CloudLayerVersion.number.desc())
            )
        ).all()
        match = next((row for row in rows if _matches(row, ask.query)), None)
        if match is not None:
            found.append((layer, match))
    chunk, marker = page(found, ask.query, lambda item: item[0].name)
    items = [
        {
            "LayerName": layer.name,
            "LayerArn": layer_arn(ask.settings, ask.region, layer.name),
            "LatestMatchingVersion": _item(ask.settings, ask.region, layer.name, row),
        }
        for layer, row in chunk
    ]
    body: dict[str, Any] = {"Layers": items}
    if marker:
        body["NextMarker"] = marker
    return Reply(body=body)


async def delete_layer_version(ask: Ask) -> Reply:
    """DeleteLayerVersion: the version is hidden from now on. Its zip stays for the functions that
    already use it."""
    name, _ = layer_ref(ask.path["LayerName"], ask.settings, ask.region)
    check_key(ask.caller, name)
    row = await version_row(ask.session, name, _version_number(ask.path.get("VersionNumber")))
    if row is None:
        raise not_found("The resource you requested does not exist.")
    row.removed = True
    return Reply(status=204)


async def attach(
    session: AsyncSession, settings: ComputeSettings, region: str, caller: Caller, given: Any
) -> list[dict[str, Any]]:
    """The layers of a function, checked: each names a version that exists here, and none is used
    twice.

    Each is kept as its ARN, size and code hash, so the function's configuration shows the size
    without a read.
    """
    if given is None:
        return []
    if (
        not isinstance(given, list)
        or len(given) > MAX_LAYERS
        or not all(isinstance(item, str) for item in given)
    ):
        raise invalid(f"Layers is a list of at most {MAX_LAYERS} layer version ARNs.")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in given:
        name, number = parse_version(raw, settings, region)
        if name in seen:
            raise invalid("Cannot reference duplicate layer.")
        seen.add(name)
        if not may_use(caller.function_prefix, name):
            raise invalid("This key may not use that layer name.")
        row = await version_row(session, name, number)
        if row is None:
            raise invalid(f"Layer version {raw} does not exist.")
        out.append(
            {
                "arn": version_arn(settings, region, name, number),
                "size": row.code_size,
                "sha256": row.code_sha256,
            }
        )
    return out


async def load(session: AsyncSession, config: dict[str, Any]) -> tuple[tuple[str, bytes], ...]:
    """The zips of a function's layers, in order, with their hashes. A removed version is still
    loaded."""
    out: list[tuple[str, bytes]] = []
    for entry in config.get("layers") or []:
        _, _, name, number = _split(entry["arn"])
        row = await version_row(session, name, int(number or 0), keep_removed=True)
        if row is None:
            raise invalid(f"Layer version {entry['arn']} does not exist.")
        out.append((row.code_sha256, row.code))
    return tuple(out)


def check_package(config: dict[str, Any]) -> None:
    """A container image cannot take layers: Lambda refuses the pair, and so does this machine."""
    if config.get("package") == "Image" and config.get("layers"):
        raise invalid("Layers can be used only with zip packages.")


async def list_or_find(ask: Ask) -> Reply:
    """GET on the layers path: a list, or GetLayerVersionByArn when the query says
    `find=LayerVersion`."""
    if ask.query.get("find") == "LayerVersion":
        return await get_layer_version_by_arn(ask)
    return await list_layers(ask)
