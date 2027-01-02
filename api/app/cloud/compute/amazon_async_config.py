"""Lambda's event invoke config: the retries, the age limit and the destinations of asynchronous
calls.

A destination is one of our standard SQS queues or one of our functions. SNS topics and EventBridge
buses are refused, because this machine does not send to them. Each config belongs to one qualifier.
"""

from __future__ import annotations

import re
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import queues
from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.amazon_async_queue import NO_QUALIFIER, config_for
from app.cloud.compute.amazon_functions_common import (
    Ask,
    Reply,
    check_key,
    function_arn,
    function_ref,
    invalid,
    iso,
    not_found,
    page,
    qualifier_or_none,
    refuse_feature,
)
from app.cloud.compute.tables_amazon_async import CloudEventInvokeConfig

SQS_ARN = re.compile(r"arn:aws:sqs:([a-z0-9-]+):(\d{12}):([A-Za-z0-9_-]{1,70}(?:\.fifo)?)")
LAMBDA_ARN = re.compile(
    r"arn:aws:lambda:([a-z0-9-]+):(\d{12}):function:([a-zA-Z0-9_-]{1,64})(?::(\$LATEST|[a-zA-Z0-9_-]{1,128}))?"
)
NOT_BUILT = ("arn:aws:sns:", "arn:aws:events:")


def _retries(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 2:
        raise invalid("MaximumRetryAttempts is a whole number from 0 to 2.")
    return value


def _age(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 60 <= value <= 21600:
        raise invalid("MaximumEventAgeInSeconds is a whole number from 60 to 21600.")
    return value


def _arn_of(value: Any) -> str | None:
    """The ARN of one destination. An empty destination clears it."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise invalid("OnSuccess and OnFailure are objects with a Destination.")
    text = value.get("Destination")
    if text is not None and not isinstance(text, str):
        raise invalid("A Destination is an ARN, as text.")
    return text or None


async def _check_queue(ask: Ask, session: AsyncSession, found: re.Match[str]) -> None:
    region, account, name = found.groups()
    if region != ask.region or account != ask.call.settings.cloud_account_id:
        raise invalid("The destination queue must be in this machine's region and account.")
    if name.endswith(".fifo"):
        raise invalid("A destination queue must be a standard queue, not a FIFO queue.")
    if await queues.by_name(session, name) is None:
        raise invalid("The destination queue does not exist.")


async def _check_function(ask: Ask, session: AsyncSession, found: re.Match[str], own: str) -> None:
    region, account, name, qualifier = found.groups()
    if region != ask.region or account != ask.settings.functions_account_id:
        raise invalid("The destination function must be in this machine's region and account.")
    if name == own:
        raise invalid("A function cannot be its own destination.")
    row = await store.find(session, name)
    if row is None:
        raise invalid("The destination function does not exist.")
    if qualifier and qualifier != NO_QUALIFIER:
        exists = (
            await store.get_version(session, row, int(qualifier))
            if qualifier.isdigit()
            else await store.get_alias(session, row, qualifier)
        )
        if exists is None:
            raise invalid("The qualifier of the destination function does not exist.")


async def _destination(ask: Ask, session: AsyncSession, text: str | None, own: str) -> str | None:
    """Checks one destination and returns it. Only our SQS queues and our functions are accepted."""
    if text is None:
        return None
    if text.startswith(NOT_BUILT):
        raise refuse_feature("A destination to an SNS topic or an EventBridge bus")
    if queue := SQS_ARN.fullmatch(text):
        await _check_queue(ask, session, queue)
    elif function := LAMBDA_ARN.fullmatch(text):
        await _check_function(ask, session, function, own)
    else:
        raise invalid(
            "A destination is an SQS queue ARN or a Lambda function ARN, such as "
            "arn:aws:sqs:region:000000000000:name."
        )
    return text


async def _apply(
    ask: Ask, session: AsyncSession, row: CloudEventInvokeConfig, own: str, partial: bool
) -> None:
    """Sets the fields the call names. A put clears the fields it does not name; an update keeps
    them."""
    params = ask.params
    destinations = params.get("DestinationConfig") or {}
    if not isinstance(destinations, dict):
        raise invalid("DestinationConfig is an object with OnSuccess and OnFailure.")
    named = ("MaximumRetryAttempts", "MaximumEventAgeInSeconds")
    if not any(key in params for key in named) and not any(
        key in destinations for key in ("OnSuccess", "OnFailure")
    ):
        raise invalid(
            "Set at least one of MaximumRetryAttempts, MaximumEventAgeInSeconds or "
            "DestinationConfig."
        )
    if "MaximumRetryAttempts" in params:
        row.max_retries = _retries(params["MaximumRetryAttempts"])
    elif not partial:
        row.max_retries = None
    if "MaximumEventAgeInSeconds" in params:
        row.max_age_s = _age(params["MaximumEventAgeInSeconds"])
    elif not partial:
        row.max_age_s = None
    for key, field in (("OnSuccess", "on_success"), ("OnFailure", "on_failure")):
        if key in destinations:
            text = await _destination(ask, session, _arn_of(destinations[key]), own)
            setattr(row, field, text)
        elif not partial:
            setattr(row, field, None)


def _shape(ask: Ask, row: CloudEventInvokeConfig) -> dict[str, Any]:
    out: dict[str, Any] = {
        "FunctionArn": function_arn(ask.settings, ask.region, row.function_name, row.qualifier),
        "LastModified": iso(row.updated_at),
    }
    if row.max_retries is not None:
        out["MaximumRetryAttempts"] = row.max_retries
    if row.max_age_s is not None:
        out["MaximumEventAgeInSeconds"] = row.max_age_s
    destinations = {}
    if row.on_success:
        destinations["OnSuccess"] = {"Destination": row.on_success}
    if row.on_failure:
        destinations["OnFailure"] = {"Destination": row.on_failure}
    if destinations:
        out["DestinationConfig"] = destinations
    return out


async def _need(ask: Ask, name: str, qualifier: str) -> None:
    """The function must exist, and so must the version or alias the qualifier names."""
    session = ask.session
    row = await store.need(session, ask.settings, ask.region, name)
    if qualifier == NO_QUALIFIER:
        return
    if qualifier.isdigit():
        if await store.get_version(session, row, int(qualifier)) is None:
            raise not_found(f"Version not found: {qualifier}")
    elif await store.get_alias(session, row, qualifier) is None:
        raise not_found(f"Alias not found: {qualifier}")


def _target(ask: Ask) -> tuple[str, str]:
    name, arn_qualifier = function_ref(
        ask.path["FunctionName"], ask.region, ask.settings.functions_account_id
    )
    check_key(ask.caller, name)
    return name, qualifier_or_none(ask.query.get("Qualifier")) or arn_qualifier or NO_QUALIFIER


async def _existing(ask: Ask, name: str, qualifier: str) -> CloudEventInvokeConfig:
    row = await config_for(ask.session, name, qualifier)
    if row is None:
        raise not_found(f"The function event invoke config does not exist: {name}:{qualifier}")
    return row


async def put_config(ask: Ask) -> Reply:
    """PutFunctionEventInvokeConfig: creates the config, or replaces it when it exists."""
    name, qualifier = _target(ask)
    await _need(ask, name, qualifier)
    row = await config_for(ask.session, name, qualifier)
    if row is None:
        row = CloudEventInvokeConfig(function_name=name, qualifier=qualifier)
        ask.session.add(row)
    await _apply(ask, ask.session, row, name, partial=False)
    row.updated_at = ask.now
    await ask.session.flush()
    return Reply(body=_shape(ask, row))


async def update_config(ask: Ask) -> Reply:
    """UpdateFunctionEventInvokeConfig: changes the fields the call names, and needs a config to
    exist."""
    name, qualifier = _target(ask)
    await _need(ask, name, qualifier)
    row = await _existing(ask, name, qualifier)
    await _apply(ask, ask.session, row, name, partial=True)
    row.updated_at = ask.now
    await ask.session.flush()
    return Reply(body=_shape(ask, row))


async def get_config(ask: Ask) -> Reply:
    name, qualifier = _target(ask)
    await _need(ask, name, qualifier)
    return Reply(body=_shape(ask, await _existing(ask, name, qualifier)))


async def delete_config(ask: Ask) -> Reply:
    name, qualifier = _target(ask)
    await _need(ask, name, qualifier)
    await ask.session.delete(await _existing(ask, name, qualifier))
    await ask.session.flush()
    return Reply(status=204)


async def list_configs(ask: Ask) -> Reply:
    """ListFunctionEventInvokeConfigs: the configs of one function, one per qualifier, in pages."""
    name, _ = _target(ask)
    await store.need(ask.session, ask.settings, ask.region, name)
    query = select(CloudEventInvokeConfig).where(CloudEventInvokeConfig.function_name == name)
    rows = await ask.session.scalars(query.order_by(CloudEventInvokeConfig.qualifier))
    chunk, marker = page(list(rows), ask.query, lambda row: row.qualifier)
    body: dict[str, Any] = {"FunctionEventInvokeConfigs": [_shape(ask, row) for row in chunk]}
    if marker:
        body["NextMarker"] = marker
    return Reply(body=body)
