"""The runs of 1st gen functions: how a run is kept, what its input may hold, and the events of
Pub/Sub topics.

A run is kept in the transaction of the call that makes it, and handed to the runner when that call
is
made. The runner reads the row after the transaction ends (see google_gen1_runner.py). A publish to
a topic
that a live function listens to makes one event run for each such function, in the publish's
transaction,
so a publish that cannot run them is refused as a whole.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call
from app.cloud.compute import google_gen1_handoff as handoff
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_gen1 import GoogleGen1Function, GoogleGen1Run
from app.cloud.containers.settings_containers import ContainerSettings
from app.cloud.topics import google_values as v

QUEUED = "QUEUED"
TERMINAL = ("SUCCESS", "FAILURE", "TIMEOUT", "INTERNAL_ERROR")
# The input of one box, in bytes. The box gets it in one environment variable, so it is kept small.
DATA_MAX = 32 * 1024
# The output of a box kept in its row, in characters.
RESULT_MAX = 64 * 1024
# The event types of Pub/Sub triggers: the short name and the long one that Google's event types
# use.
EVENT_TYPES = ("google.pubsub.topic.publish", "providers/cloud.pubsub/eventTypes/topic.publish")
PUBSUB_MESSAGE = "type.googleapis.com/google.pubsub.v1.PubsubMessage"
OFF = (
    "Functions are off on this server: set GOOGLE_FUNCTIONS_ENABLED=true and "
    "CLOUD_RUN_CONTAINERS=true to run them."
)


def check_on() -> None:
    """A run needs the functions switched on and the container service on. Otherwise it is refused
    with a sentence."""
    fn = GoogleFunctionsSettings()
    if not fn.google_functions_enabled or not ContainerSettings().cloud_run_containers:
        raise v.precondition(OFF)


def data_of(text: str) -> str:
    if len(text.encode("utf-8")) > DATA_MAX:
        raise v.bad(
            f"The input is over {DATA_MAX // 1024} KB, which is the most one run of this server "
            f"takes."
        )
    return text


async def new_run(
    session: AsyncSession,
    project: str,
    location: str,
    function_id: str,
    kind: str,
    data: str,
    now: datetime,
) -> GoogleGen1Run:
    row = GoogleGen1Run(
        run_id=str(uuid.uuid4()),
        project=project,
        location=location,
        function_id=function_id,
        kind=kind,
        status=QUEUED,
        data=data,
        result="",
        message="",
        create_time=now,
        finish_time=None,
    )
    session.add(row)
    await session.flush()
    return row


async def start_run(
    session: AsyncSession,
    project: str,
    location: str,
    function_id: str,
    kind: str,
    data: str,
    now: datetime,
) -> GoogleGen1Run:
    """Keeps a run and hands it to the runner. With no runner the hand-off is refused, which undoes
    the call."""
    row = await new_run(session, project, location, function_id, kind, data_of(data), now)
    handoff.handoff(row.run_id)
    return row


async def run_row(
    session: AsyncSession, run_id: str, *, lock: bool = False
) -> GoogleGen1Run | None:
    query = select(GoogleGen1Run).where(GoogleGen1Run.run_id == run_id)
    if lock:
        query = query.with_for_update()
    return (await session.execute(query)).scalar_one_or_none()


def _listens(body: dict[str, Any], topic: str) -> bool:
    trigger = body.get("eventTrigger")
    return (
        isinstance(trigger, dict)
        and trigger.get("resource") == topic
        and trigger.get("eventType") in EVENT_TYPES
    )


async def fan_out_event(
    call: Call, project: str, topic: str, data: bytes, attributes: dict[str, str], message_id: str
) -> None:
    """Makes one event run for each live 1st gen function that listens to the topic. `topic` is its
    full name.

    The input is the event as Google's background functions get it: the message, and a context with
    its ID,
    time, type and resource. The runner runs the box after the publish's transaction ends.
    """
    rows = (
        await call.session.scalars(
            select(GoogleGen1Function).where(
                GoogleGen1Function.project == project,
                GoogleGen1Function.location == call.settings.cloud_region,
                GoogleGen1Function.state == "ACTIVE",
            )
        )
    ).all()
    listening = [row for row in rows if _listens(row.body, topic)]
    if not listening:
        return
    check_on()
    stamp = v.stamp(call.now)
    for row in listening:
        event = {
            "data": {
                "@type": PUBSUB_MESSAGE,
                "attributes": attributes,
                "data": v.encode(data),
                "messageId": message_id,
                "publishTime": stamp,
            },
            "context": {
                "eventId": message_id,
                "timestamp": stamp,
                "eventType": EVENT_TYPES[0],
                "resource": {
                    "service": "pubsub.googleapis.com",
                    "name": topic,
                    "type": PUBSUB_MESSAGE,
                },
            },
        }
        await start_run(
            call.session,
            project,
            call.settings.cloud_region,
            row.function_id,
            "event",
            json.dumps(event),
            call.now,
        )
