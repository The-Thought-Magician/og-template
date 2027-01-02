"""Lambda event source mappings from our own queues: a queue's messages are sent to a function in
batches.

A mapping reads the queue in the background (see amazon_event_poller.py), calls the function with
the batch in
SQS's event shape, and deletes the messages the call does not report as failed. Streams and topics
are not
queues, so a mapping to them is refused with the cloud's kind of sentence.
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy import delete, select

from app.cloud import queues
from app.cloud.auth import Caller
from app.cloud.compute import amazon_event_filter as event_filter
from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.access import may_use
from app.cloud.compute.amazon_functions_common import (
    Ask,
    Reply,
    check_key,
    conflict,
    denied,
    function_arn,
    function_ref,
    int_param,
    invalid,
    not_found,
    page,
    refuse_feature,
    refuse_present,
    tags_param,
)
from app.cloud.compute.tables_amazon_lambda import CloudEventSourceMapping

SQS_ARN = re.compile(r"arn:aws:sqs:([a-z0-9-]+):(\d{12}):([a-zA-Z0-9_-]{1,80}(?:\.fifo)?)")
RESPONSE_TYPES = ("ReportBatchItemFailures",)
# The settings of a stream, a topic, a Kafka cluster, a database or a poller pool: none of them is a
# queue here.
NOT_HERE = (
    "KMSKeyArn",
    "MetricsConfig",
    "LoggingConfig",
    "StartingPosition",
    "StartingPositionTimestamp",
    "ParallelizationFactor",
    "DestinationConfig",
    "MaximumRecordAgeInSeconds",
    "BisectBatchOnFunctionError",
    "MaximumRetryAttempts",
    "TumblingWindowInSeconds",
    "Topics",
    "Queues",
    "SourceAccessConfigurations",
    "SelfManagedEventSource",
    "AmazonManagedKafkaEventSourceConfig",
    "SelfManagedKafkaEventSourceConfig",
    "DocumentDBEventSourceConfig",
    "ProvisionedPollerConfig",
)
MAX_BATCH = 10000
MAX_WINDOW = 300


def _mapping_arn(settings: Any, region: str, uid: str) -> str:
    return f"arn:aws:lambda:{region}:{settings.functions_account_id}:event-source-mapping:{uid}"


def _source_queue(ask: Ask, raw: Any) -> str:
    """The name of our queue a mapping reads. A stream, a topic or another account's queue is
    refused."""
    if not isinstance(raw, str) or not raw:
        raise invalid("EventSourceArn is the ARN of one of our queues.")
    found = SQS_ARN.fullmatch(raw)
    if found is None:
        if raw.startswith("arn:aws:sns:"):
            raise invalid(
                "Amazon SNS topics are not an event source for a Lambda mapping on this machine."
            )
        if raw.startswith(("arn:aws:kinesis:", "arn:aws:dynamodb:")):
            raise refuse_feature(
                "Kinesis and DynamoDB stream sources, because no stream service is on this machine"
            )
        if raw.startswith("arn:aws:kafka:") or raw.startswith("arn:aws:mq:"):
            raise refuse_feature(
                "Kafka and broker sources, because no such service is on this machine"
            )
        raise invalid("EventSourceArn is the ARN of one of our queues.")
    if found.group(1) != ask.region or found.group(2) != ask.call.settings.cloud_account_id:
        raise invalid("The queue is not one of this machine's queues.")
    return found.group(3)


def _config(params: dict[str, Any], current: dict[str, Any] | None) -> dict[str, Any]:
    """The settings a mapping keeps: the batch, the window, the response types and the scaling, with
    the given changes."""
    out = dict(
        current
        or {
            "batch_size": 10,
            "window": 0,
            "response_types": [],
            "scaling": None,
            "tags": {},
            "filters": [],
        }
    )
    batch = int_param(params, "BatchSize", 1, MAX_BATCH)
    if batch is not None:
        out["batch_size"] = batch
    window = int_param(params, "MaximumBatchingWindowInSeconds", 0, MAX_WINDOW)
    if window is not None:
        out["window"] = window
    if "FunctionResponseTypes" in params:
        given = params.get("FunctionResponseTypes") or []
        if not isinstance(given, list) or any(item not in RESPONSE_TYPES for item in given):
            raise invalid("FunctionResponseTypes takes ReportBatchItemFailures only.")
        out["response_types"] = list(given)
    if params.get("ScalingConfig") is not None:
        scaling = params["ScalingConfig"]
        if not isinstance(scaling, dict):
            raise invalid("ScalingConfig is an object with MaximumConcurrency.")
        maximum = scaling.get("MaximumConcurrency")
        if maximum is not None and (not isinstance(maximum, int) or not 2 <= maximum <= 1000):
            raise invalid("MaximumConcurrency is a whole number from 2 to 1000.")
        out["scaling"] = maximum
    if "Tags" in params:
        out["tags"] = tags_param(params.get("Tags"))
    if "FilterCriteria" in params:
        try:
            out["filters"] = event_filter.from_criteria(params.get("FilterCriteria"))
        except event_filter.FilterError as error:
            raise invalid(str(error)) from None
    return out


def _view_json(settings: Any, region: str, row: CloudEventSourceMapping) -> dict[str, Any]:
    """Lambda's EventSourceMappingConfiguration for one mapping."""
    cfg = row.config
    out: dict[str, Any] = {
        "UUID": row.uuid,
        "BatchSize": cfg["batch_size"],
        "MaximumBatchingWindowInSeconds": cfg["window"],
        "EventSourceArn": row.source_arn,
        "FunctionArn": function_arn(settings, region, row.function_name, row.qualifier or None),
        "LastModified": row.last_modified.timestamp(),
        "State": "Enabled" if row.enabled else "Disabled",
        "StateTransitionReason": row.state_reason or "User action",
        "EventSourceMappingArn": _mapping_arn(settings, region, row.uuid),
    }
    if row.last_result:
        out["LastProcessingResult"] = row.last_result
    if cfg.get("response_types"):
        out["FunctionResponseTypes"] = list(cfg["response_types"])
    if cfg.get("scaling") is not None:
        out["ScalingConfig"] = {"MaximumConcurrency": cfg["scaling"]}
    criteria = event_filter.view_of(list(cfg.get("filters") or []))
    if criteria is not None:
        out["FilterCriteria"] = criteria
    return out


async def _row(ask: Ask, uid: str) -> CloudEventSourceMapping:
    """The mapping with this UUID, if the key may see both its function and its queue. Others are
    not found."""
    row = await ask.session.scalar(
        select(CloudEventSourceMapping).where(CloudEventSourceMapping.uuid == uid)
    )
    if row is None or not _visible(ask.caller, row):
        raise not_found("The resource you requested does not exist.")
    return row


def _visible(caller: Caller, row: CloudEventSourceMapping) -> bool:
    """A key sees a mapping when it may use the function and the queue the mapping names."""
    return may_use(caller.function_prefix, row.function_name) and caller.may_use_queue(
        row.queue_name
    )


async def create_mapping(ask: Ask) -> Reply:
    """CreateEventSourceMapping: the queue and the function must exist here, and the key must be
    allowed both."""
    params = ask.params
    refuse_present(params, NOT_HERE)
    if params.get("FunctionName") is None:
        raise invalid("FunctionName is required.")
    queue_name = _source_queue(ask, params.get("EventSourceArn"))
    if not ask.caller.may_use_queue(queue_name):
        raise denied("This key may not use that queue.")
    queue = await queues.by_name(ask.session, queue_name)
    if queue is None:
        raise invalid(f"The queue {queue_name} does not exist on this machine.")
    name, qualifier = function_ref(
        str(params["FunctionName"]), ask.region, ask.settings.functions_account_id
    )
    check_key(ask.caller, name)
    row = await store.need(ask.session, ask.settings, ask.region, name)
    await store.view_of(ask.session, ask.settings, ask.region, row, qualifier)
    source = f"arn:aws:sqs:{ask.region}:{ask.call.settings.cloud_account_id}:{queue_name}"
    same = await ask.session.scalar(
        select(CloudEventSourceMapping.id).where(
            CloudEventSourceMapping.source_arn == source,
            CloudEventSourceMapping.function_name == name,
            CloudEventSourceMapping.qualifier == (qualifier or ""),
        )
    )
    if same is not None:
        raise conflict("An event source mapping for this queue and function already exists.")
    enabled = params.get("Enabled", True)
    if not isinstance(enabled, bool):
        raise invalid("Enabled is true or false.")
    mapping = CloudEventSourceMapping(
        uuid=str(uuid.uuid4()),
        function_name=name,
        qualifier=qualifier or "",
        source_arn=source,
        queue_name=queue_name,
        config=_config(params, None),
        enabled=enabled,
        state_reason="",
        last_result="",
        last_modified=ask.now,
        created_at=ask.now,
    )
    ask.session.add(mapping)
    await ask.session.flush()
    return Reply(status=202, body=_view_json(ask.settings, ask.region, mapping))


async def get_mapping(ask: Ask) -> Reply:
    row = await _row(ask, ask.path["UUID"])
    return Reply(body=_view_json(ask.settings, ask.region, row))


async def list_mappings(ask: Ask) -> Reply:
    """The mappings a key may see, filtered by the function and the queue the query names, in order
    of creation."""
    wanted_arn = ask.query.get("EventSourceArn")
    wanted_fn = ask.query.get("FunctionName")
    rows = (
        await ask.session.scalars(
            select(CloudEventSourceMapping).order_by(CloudEventSourceMapping.id)
        )
    ).all()
    shown = []
    for row in rows:
        if not _visible(ask.caller, row):
            continue
        if wanted_arn and row.source_arn != wanted_arn:
            continue
        if (
            wanted_fn
            and row.function_name
            != function_ref(wanted_fn, ask.region, ask.settings.functions_account_id)[0]
        ):
            continue
        shown.append(row)
    chunk, marker = page(shown, ask.query, lambda row: row.uuid)
    body: dict[str, Any] = {
        "EventSourceMappings": [_view_json(ask.settings, ask.region, row) for row in chunk]
    }
    if marker:
        body["NextMarker"] = marker
    return Reply(body=body)


async def update_mapping(ask: Ask) -> Reply:
    """UpdateEventSourceMapping: the function, the enabled state, the batch and the window, the
    response types and the scaling."""
    params = ask.params
    refuse_present(params, NOT_HERE)
    row = await _row(ask, ask.path["UUID"])
    if params.get("FunctionName") is not None:
        name, qualifier = function_ref(
            str(params["FunctionName"]), ask.region, ask.settings.functions_account_id
        )
        check_key(ask.caller, name)
        fn = await store.need(ask.session, ask.settings, ask.region, name)
        await store.view_of(ask.session, ask.settings, ask.region, fn, qualifier)
        row.function_name = name
        row.qualifier = qualifier or ""
    if "Enabled" in params:
        if not isinstance(params["Enabled"], bool):
            raise invalid("Enabled is true or false.")
        row.enabled = params["Enabled"]
    row.config = _config(params, dict(row.config))
    row.last_modified = ask.now
    await ask.session.flush()
    return Reply(status=202, body=_view_json(ask.settings, ask.region, row))


async def drop_for_function(session: Any, name: str) -> None:
    """Deletes the mappings of a function that is deleted. Whether Lambda keeps them is not
    confirmed; they go here."""
    await session.execute(
        delete(CloudEventSourceMapping).where(CloudEventSourceMapping.function_name == name)
    )


async def delete_mapping(ask: Ask) -> Reply:
    """DeleteEventSourceMapping: the mapping goes at once. Messages it has in flight return to the
    queue after their visibility."""
    row = await _row(ask, ask.path["UUID"])
    body = _view_json(ask.settings, ask.region, row)
    body["State"] = "Deleting"
    await ask.session.delete(row)
    await ask.session.flush()
    return Reply(status=202, body=body)
