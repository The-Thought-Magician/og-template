"""Aliases, tags, reserved concurrency and the account's numbers, for the Lambda calls.

A reserved concurrency is a share of the machine's function calls that one function may use at once.
Tags are kept on the function only: a tag on a version or an alias is refused.
"""

from __future__ import annotations

from typing import Any

from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.amazon_functions_common import (
    ALIAS_NAME,
    MAX_TAGS,
    Ask,
    Reply,
    check_key,
    conflict,
    function_arn,
    function_ref,
    int_param,
    invalid,
    not_found,
    page,
    precondition,
    refuse_feature,
    string_param,
    tags_param,
)
from app.cloud.compute.amazon_functions_shape import alias as alias_shape
from app.cloud.compute.tables_compute import CloudFunction, CloudFunctionAlias

MIB = 1024 * 1024


def _version_number(params: dict[str, Any]) -> str:
    """The version an alias points at. It must be a published number: $LATEST is refused."""
    text = string_param(params, "FunctionVersion", high=20)
    if text is None or not text.isdigit():
        raise invalid(
            "FunctionVersion is a version number: publish a version first, then point the "
            "alias at it."
        )
    return text


def _routing(value: Any, published: set[str], target: str) -> dict[str, float]:
    """The routing weights of an alias: at most one second version, published, with a weight above 0
    and below 1."""
    if value is None:
        return {}
    weights = value.get("AdditionalVersionWeights") if isinstance(value, dict) else None
    if not weights:
        return {}
    if not isinstance(weights, dict) or len(weights) > 1:
        raise invalid("RoutingConfig takes one second version in AdditionalVersionWeights.")
    out: dict[str, float] = {}
    for version, weight in weights.items():
        if not str(version).isdigit() or str(version) == target:
            raise invalid("The second version of a routing weight is another version number.")
        if str(version) not in published:
            raise invalid("The second version of a routing weight does not exist.")
        if (
            isinstance(weight, bool)
            or not isinstance(weight, int | float)
            or not 0 < float(weight) < 1
        ):
            raise invalid("A routing weight is a number above 0 and below 1.")
        out[str(version)] = float(weight)
    return out


def _version_numbers(rows: list[Any]) -> set[str]:
    return {str(v.number) for v in rows}


async def _need_alias(ask: Ask, row: CloudFunction, name: str) -> CloudFunctionAlias:
    alias = await store.get_alias(ask.session, row, ask.path["Name"])
    if alias is None:
        raise not_found(
            f"Cannot find alias arn: "
            f"{function_arn(ask.settings, ask.region, name, ask.path['Name'])}"
        )
    return alias


async def _function(ask: Ask) -> tuple[str, CloudFunction]:
    name, _ = function_ref(ask.path["FunctionName"], ask.region, ask.settings.functions_account_id)
    check_key(ask.caller, name)
    return name, await store.need(ask.session, ask.settings, ask.region, name)


async def create_alias(ask: Ask) -> Reply:
    name, row = await _function(ask)
    alias_name = string_param(ask.params, "Name", required=True, high=128)
    if alias_name is None or not ALIAS_NAME.fullmatch(alias_name):
        raise invalid(
            "An alias name is 1 to 128 letters, digits, dashes or underscores, and not only digits."
        )
    if await store.get_alias(ask.session, row, alias_name) is not None:
        raise conflict(f"Alias already exists: {alias_name}")
    version = _version_number(ask.params)
    published = _version_numbers(await store.versions_of(ask.session, row))
    if version not in published:
        raise not_found(
            f"Function not found: {function_arn(ask.settings, ask.region, name, version)}"
        )
    alias = CloudFunctionAlias(
        function_id=row.id,
        name=alias_name,
        version=version,
        description=string_param(ask.params, "Description", high=256) or "",
        routing=_routing(ask.params.get("RoutingConfig"), published, version),
        revision=store.new_revision(),
        created_at=ask.now,
        updated_at=ask.now,
    )
    ask.session.add(alias)
    await ask.session.flush()
    return Reply(status=201, body=alias_shape(ask.settings, ask.region, name, alias))


async def get_alias(ask: Ask) -> Reply:
    name, row = await _function(ask)
    alias = await _need_alias(ask, row, name)
    return Reply(status=200, body=alias_shape(ask.settings, ask.region, name, alias))


async def update_alias(ask: Ask) -> Reply:
    params = ask.params
    name, row = await _function(ask)
    alias = await _need_alias(ask, row, name)
    given = params.get("RevisionId")
    if given is not None and given != alias.revision:
        raise precondition("The revision ID does not match: the alias changed since it was read.")
    published = _version_numbers(await store.versions_of(ask.session, row))
    if params.get("FunctionVersion") is not None:
        version = _version_number(params)
        if version not in published:
            raise not_found(
                f"Function not found: {function_arn(ask.settings, ask.region, name, version)}"
            )
        alias.version = version
    if "Description" in params:
        alias.description = string_param(params, "Description", high=256) or ""
    if "RoutingConfig" in params:
        alias.routing = _routing(params.get("RoutingConfig"), published, alias.version)
    alias.revision = store.new_revision()
    alias.updated_at = ask.now
    await ask.session.flush()
    return Reply(status=200, body=alias_shape(ask.settings, ask.region, name, alias))


async def delete_alias(ask: Ask) -> Reply:
    name, row = await _function(ask)
    alias = await _need_alias(ask, row, name)
    await ask.session.delete(alias)
    await ask.session.flush()
    return Reply(status=204)


async def list_aliases(ask: Ask) -> Reply:
    name, row = await _function(ask)
    items = await store.aliases_of(ask.session, row)
    wanted = ask.query.get("FunctionVersion")
    if wanted:
        items = [a for a in items if a.version == wanted]
    chunk, marker = page(items, ask.query, lambda a: a.name)
    body: dict[str, Any] = {
        "Aliases": [alias_shape(ask.settings, ask.region, name, a) for a in chunk]
    }
    if marker:
        body["NextMarker"] = marker
    return Reply(status=200, body=body)


def _tagged_name(ask: Ask) -> str:
    """The function a tagging ARN names. Versions and aliases are refused: tags are kept on the
    function."""
    name, qualifier = function_ref(
        ask.path["Resource"], ask.region, ask.settings.functions_account_id
    )
    if qualifier is not None:
        raise refuse_feature("Tags on a version or an alias")
    check_key(ask.caller, name)
    return name


async def tag_resource(ask: Ask) -> Reply:
    name = _tagged_name(ask)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    merged = dict(row.tags)
    merged.update(tags_param(ask.params.get("Tags")))
    if len(merged) > MAX_TAGS:
        raise invalid(f"A function takes {MAX_TAGS} tags at most.")
    row.tags = merged
    await ask.session.flush()
    return Reply(status=204)


async def list_tags(ask: Ask) -> Reply:
    name = _tagged_name(ask)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    return Reply(status=200, body={"Tags": dict(row.tags)})


async def untag_resource(ask: Ask) -> Reply:
    name = _tagged_name(ask)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    keys = ask.lists.get("tagKeys", [])
    if not keys:
        raise invalid("TagKeys lists the tags to remove.")
    row.tags = {k: v for k, v in dict(row.tags).items() if k not in keys}
    await ask.session.flush()
    return Reply(status=204)


async def put_concurrency(ask: Ask) -> Reply:
    name, row = await _function(ask)
    limit = ask.settings.functions_max_concurrent
    value = int_param(ask.params, "ReservedConcurrentExecutions", 0, limit)
    if value is None:
        raise invalid(f"ReservedConcurrentExecutions is a whole number from 0 to {limit}.")
    others = await store.reserved_total(ask.session) - (row.reserved or 0)
    if others + value > limit:
        raise invalid(
            "The reserved concurrency of all functions is more than this machine runs at once."
        )
    row.reserved = value
    await ask.session.flush()
    return Reply(status=200, body={"ReservedConcurrentExecutions": value})


async def get_concurrency(ask: Ask) -> Reply:
    _, row = await _function(ask)
    body: dict[str, Any] = (
        {} if row.reserved is None else {"ReservedConcurrentExecutions": row.reserved}
    )
    return Reply(status=200, body=body)


async def delete_concurrency(ask: Ask) -> Reply:
    _, row = await _function(ask)
    row.reserved = None
    await ask.session.flush()
    return Reply(status=204)


async def account_settings(ask: Ask) -> Reply:
    """The machine's own limits and usage, in Lambda's names. They are this machine's numbers, not
    the cloud's."""
    s = ask.settings
    reserved = await store.reserved_total(ask.session)
    rows = await store.all_functions(ask.session)
    limit = {
        "TotalCodeSize": s.functions_max_unzipped_mb * MIB * 10,
        "CodeSizeUnzipped": s.functions_max_unzipped_mb * MIB,
        "CodeSizeZipped": s.functions_max_code_mb * MIB,
        "ConcurrentExecutions": s.functions_max_concurrent,
        "UnreservedConcurrentExecutions": max(0, s.functions_max_concurrent - reserved),
    }
    usage = {"TotalCodeSize": sum(int(r.code_size or 0) for r in rows), "FunctionCount": len(rows)}
    return Reply(status=200, body={"AccountLimit": limit, "AccountUsage": usage})
