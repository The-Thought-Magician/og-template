"""The function calls of Lambda: create, read, change the code or the settings, publish versions,
list and delete.

Each call checks the key first, then the settings and the code, then writes in the one transaction.
A change of code or settings removes the warm boxes of the function, so the next call runs the new
code.
"""

from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.compute import (
    amazon_async_queue,
    amazon_event_mappings,
    amazon_function_urls,
    amazon_layers,
)
from app.cloud.compute import amazon_functions_code as code_files
from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.access import may_use
from app.cloud.compute.amazon_functions_common import (
    Ask,
    Reply,
    b64_sha256,
    check_key,
    conflict,
    function_arn,
    function_ref,
    invalid,
    not_found,
    page,
    plain_name,
    precondition,
    qualifier_or_none,
    refuse_feature,
    refuse_present,
    string_param,
    tags_param,
)
from app.cloud.compute.amazon_functions_config import code_of, new_config, updated_config
from app.cloud.compute.amazon_functions_run import maybe_runtime
from app.cloud.compute.amazon_functions_shape import code_location, configuration
from app.cloud.compute.settings_compute import ComputeSettings
from app.cloud.compute.tables_compute import CloudFunction

# The keys of a code change that name a bucket or a signed package: none are read on this machine.
NO_CODE_KEYS = (
    "S3Bucket",
    "S3Key",
    "S3ObjectVersion",
    "S3ObjectStorageMode",
    "SourceKMSKeyArn",
    "PublishTo",
)


def _arn(ask: Ask, name: str, version: str | None = None) -> str:
    return function_arn(ask.settings, ask.region, name, version)


def _shape(ask: Ask, name: str, view: store.View) -> dict[str, Any]:
    return configuration(
        ask.settings,
        ask.region,
        name,
        view.config,
        version=view.version,
        sha256=view.sha256,
        size=view.size,
        revision=view.revision,
        when=view.when,
    )


def _checked(data: bytes, settings: ComputeSettings) -> None:
    """The zip is opened once before it is stored, so a zip that cannot be read is refused at
    once."""
    archive, _ = code_files.open_zip(data, settings.functions_max_unzipped_mb)
    archive.close()


def _check_revision(row: CloudFunction, given: Any) -> None:
    """A call that names a revision must find that revision, or it is refused with the cloud's
    precondition error."""
    if given is not None and given != row.revision:
        raise precondition(
            "The revision ID does not match: the function changed since it was read."
        )


def _architectures(params: dict[str, Any]) -> None:
    arches = params.get("Architectures")
    if arches is not None and arches != ["x86_64"]:
        raise refuse_feature("Functions for arm64 or another architecture")


async def _drop_boxes(name: str) -> None:
    """The warm boxes of a function hold its old code or settings, so they are removed when those
    change."""
    runtime = maybe_runtime()
    if runtime is not None:
        await runtime.forget(name)


async def create_function(ask: Ask) -> Reply:
    params = ask.params
    session: AsyncSession = ask.session
    name = plain_name(params.get("FunctionName"))
    check_key(ask.caller, name)
    if await store.find(session, name) is not None:
        raise conflict(f"Function already exist: {name}")
    _architectures(params)
    config = new_config(params, ask.settings)
    config["layers"] = await amazon_layers.attach(
        session, ask.settings, ask.region, ask.caller, params.get("Layers")
    )
    amazon_layers.check_package(config)
    zipped, image = code_of(params.get("Code"), config["package"])
    now = ask.now
    if image is not None:
        config["image_uri"] = image
        data, sha, size = None, hashlib.sha256(image.encode("utf-8")).hexdigest(), 0
    else:
        code = code_files.decode(zipped, ask.settings.functions_max_code_mb)
        _checked(code.data, ask.settings)
        data, sha, size = code.data, code.sha256, code.size
    row = CloudFunction(
        name=name,
        config=config,
        code=data,
        code_sha256=sha,
        code_size=size,
        revision=store.new_revision(),
        reserved=None,
        tags=tags_param(params.get("Tags")),
        created_at=now,
        updated_at=now,
    )
    session.add(row)
    await session.flush()
    version = "$LATEST"
    if params.get("Publish") is True:
        published = await store.publish(session, row, config["description"], now)
        version = str(published.number)
    view = await store.view_of(session, ask.settings, ask.region, row, version)
    return Reply(status=201, body=_shape(ask, name, view))


async def get_function(ask: Ask) -> Reply:
    name, arn_q = function_ref(
        ask.path["FunctionName"], ask.region, ask.settings.functions_account_id
    )
    check_key(ask.caller, name)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    qualifier = qualifier_or_none(ask.query.get("Qualifier")) or arn_q
    view = await store.view_of(ask.session, ask.settings, ask.region, row, qualifier)
    body: dict[str, Any] = {
        "Configuration": _shape(ask, name, view),
        "Code": code_location(view.config),
        "Tags": dict(row.tags),
    }
    if row.reserved is not None:
        body["Concurrency"] = {"ReservedConcurrentExecutions": row.reserved}
    return Reply(status=200, body=body)


async def get_configuration(ask: Ask) -> Reply:
    name, arn_q = function_ref(
        ask.path["FunctionName"], ask.region, ask.settings.functions_account_id
    )
    check_key(ask.caller, name)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    qualifier = qualifier_or_none(ask.query.get("Qualifier")) or arn_q
    view = await store.view_of(ask.session, ask.settings, ask.region, row, qualifier)
    return Reply(status=200, body=_shape(ask, name, view))


async def update_code(ask: Ask) -> Reply:
    params = ask.params
    refuse_present(params, NO_CODE_KEYS)
    name, _ = function_ref(ask.path["FunctionName"], ask.region, ask.settings.functions_account_id)
    check_key(ask.caller, name)
    _architectures(params)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    _check_revision(row, params.get("RevisionId"))
    package = row.config.get("package", "Zip")
    zipped, image = code_of(
        {"ZipFile": params.get("ZipFile"), "ImageUri": params.get("ImageUri")}, package
    )
    now = ask.now
    config = dict(row.config)
    if image is not None:
        data, sha, size = None, hashlib.sha256(image.encode("utf-8")).hexdigest(), 0
        config["image_uri"] = image
    else:
        code = code_files.decode(zipped, ask.settings.functions_max_code_mb)
        _checked(code.data, ask.settings)
        data, sha, size = code.data, code.sha256, code.size
    if params.get("DryRun") is True:
        view = store.View(
            "$LATEST",
            config,
            data,
            sha,
            size,
            row.revision,
            str(config.get("description", "")),
            now,
        )
        return Reply(status=200, body=_shape(ask, name, view))
    row.config = config
    row.code = data
    row.code_sha256 = sha
    row.code_size = size
    row.revision = store.new_revision()
    row.updated_at = now
    await ask.session.flush()
    await _drop_boxes(name)
    version = "$LATEST"
    if params.get("Publish") is True:
        published = await store.publish(ask.session, row, str(config.get("description", "")), now)
        version = str(published.number)
    view = await store.view_of(ask.session, ask.settings, ask.region, row, version)
    return Reply(status=200, body=_shape(ask, name, view))


async def update_configuration(ask: Ask) -> Reply:
    params = ask.params
    name, _ = function_ref(ask.path["FunctionName"], ask.region, ask.settings.functions_account_id)
    check_key(ask.caller, name)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    _check_revision(row, params.get("RevisionId"))
    config = updated_config(dict(row.config), params, ask.settings)
    if "Layers" in params:
        config["layers"] = await amazon_layers.attach(
            ask.session, ask.settings, ask.region, ask.caller, params.get("Layers")
        )
    amazon_layers.check_package(config)
    row.config = config
    row.revision = store.new_revision()
    row.updated_at = ask.now
    await ask.session.flush()
    await _drop_boxes(name)
    view = await store.view_of(ask.session, ask.settings, ask.region, row, "$LATEST")
    return Reply(status=200, body=_shape(ask, name, view))


async def delete_function(ask: Ask) -> Reply:
    name, arn_q = function_ref(
        ask.path["FunctionName"], ask.region, ask.settings.functions_account_id
    )
    check_key(ask.caller, name)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    qualifier = qualifier_or_none(ask.query.get("Qualifier")) or arn_q
    if qualifier in (None, "$LATEST"):
        await _drop_boxes(name)
        runtime = maybe_runtime()
        if runtime is not None:
            await runtime.remove_images(name)
        await amazon_function_urls.drop_for_function(ask.session, name)
        await amazon_event_mappings.drop_for_function(ask.session, name)
        # The function's async configs and waiting calls go too, so a function made again starts
        # clean.
        await amazon_async_queue.forget(ask.session, name)
        await ask.session.delete(row)
        await ask.session.flush()
        return Reply(status=204)
    if not qualifier.isdigit():
        raise invalid(
            "DeleteFunction takes a version number or $LATEST, not an alias: delete the "
            "alias instead."
        )
    version = await store.get_version(ask.session, row, int(qualifier))
    if version is None:
        raise not_found(f"Function not found: {_arn(ask, name, qualifier)}")
    for alias in await store.aliases_of(ask.session, row):
        if alias.version == qualifier:
            raise conflict(
                "The version is pointed to by an alias, so it cannot be deleted: change "
                "the alias first."
            )
    await _drop_boxes(name)
    await ask.session.delete(version)
    await ask.session.flush()
    return Reply(status=204)


def _sort_key(item: tuple[str, store.View]) -> tuple[str, int]:
    name, view = item
    return name, 0 if view.version == "$LATEST" else int(view.version)


async def list_functions(ask: Ask) -> Reply:
    if ask.query.get("MasterRegion"):
        raise refuse_feature("MasterRegion, which is for functions at the edge")
    everything = ask.query.get("FunctionVersion") == "ALL"
    entries: list[tuple[str, store.View]] = []
    for row in await store.all_functions(ask.session):
        if not may_use(ask.caller.function_prefix, row.name):
            continue
        entries.append((row.name, store.latest_view(row)))
        if everything:
            for version in await store.versions_of(ask.session, row):
                entries.append(
                    (
                        row.name,
                        await store.view_of(
                            ask.session, ask.settings, ask.region, row, str(version.number)
                        ),
                    )
                )
    entries.sort(key=_sort_key)
    chunk, marker = page(entries, ask.query, lambda it: f"{it[0]}:{it[1].version}")
    items = [_shape(ask, name, view) for name, view in chunk]
    body: dict[str, Any] = {"Functions": items}
    if marker:
        body["NextMarker"] = marker
    return Reply(status=200, body=body)


async def publish_version(ask: Ask) -> Reply:
    params = ask.params
    refuse_present(params, ("PublishTo",))
    name, _ = function_ref(ask.path["FunctionName"], ask.region, ask.settings.functions_account_id)
    check_key(ask.caller, name)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    _check_revision(row, params.get("RevisionId"))
    given = string_param(params, "CodeSha256", high=100)
    if given is not None and given != b64_sha256(row.code_sha256):
        raise invalid("CodeSha256 does not match the code of $LATEST, so no version was published.")
    description = string_param(params, "Description", high=256)
    if description is None:
        description = str(row.config.get("description", ""))
    published = await store.publish(ask.session, row, description, ask.now)
    view = await store.view_of(ask.session, ask.settings, ask.region, row, str(published.number))
    return Reply(status=201, body=_shape(ask, name, view))


async def list_versions(ask: Ask) -> Reply:
    name, _ = function_ref(ask.path["FunctionName"], ask.region, ask.settings.functions_account_id)
    check_key(ask.caller, name)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    entries: list[tuple[str, store.View]] = [(name, store.latest_view(row))]
    for version in await store.versions_of(ask.session, row):
        entries.append(
            (
                name,
                await store.view_of(
                    ask.session, ask.settings, ask.region, row, str(version.number)
                ),
            )
        )
    chunk, marker = page(entries, ask.query, lambda it: it[1].version)
    body: dict[str, Any] = {"Versions": [_shape(ask, n, view) for n, view in chunk]}
    if marker:
        body["NextMarker"] = marker
    return Reply(status=200, body=body)
