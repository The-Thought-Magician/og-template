"""Oracle Notifications' topics: create, get, list, update, delete and compartment.

A topic's name is unique in its tenancy, so the tenancy is its scope. Its OCID is kept in its
settings, and the lookups of a topic by OCID read it there.
"""

from typing import Any

from sqlalchemy import false, select
from starlette.responses import Response

from app.cloud.topics.oracle_shape import (
    CLOUD,
    Req,
    after_of,
    conflict,
    invalid,
    limit_of,
    new_id,
    not_found,
    page,
    prefix_clause,
    refuse_sorting,
    reply,
    stamp,
    text_of,
    topic_row,
)
from app.models import CloudTopic


def topic_view(row: CloudTopic, endpoint: str) -> dict[str, Any]:
    s = row.settings
    return {
        "name": row.name,
        "topicId": s["ocid"],
        "compartmentId": s["compartmentId"],
        "lifecycleState": "ACTIVE",
        "timeCreated": s["created"],
        "apiEndpoint": endpoint,
        "description": s.get("description"),
    }


def _compartment(value: str | None) -> str:
    if value is None or not value.startswith("ocid1."):
        raise invalid("compartmentId must be an OCID.")
    return value


async def create_topic(req: Req) -> Response:
    body = req.body
    name = text_of(body, "name", required=True) or ""
    compartment = _compartment(text_of(body, "compartmentId", required=True))
    if not req.caller.may_use_queue(name):
        raise not_found()
    taken = await req.session.execute(
        select(CloudTopic.id).where(
            CloudTopic.cloud == CLOUD, CloudTopic.scope == req.scope, CloudTopic.name == name
        )
    )
    if taken.first() is not None:
        raise conflict("A topic with this name already exists.")
    row = CloudTopic(
        cloud=CLOUD,
        scope=req.scope,
        name=name,
        settings={
            "ocid": new_id("onstopic"),
            "compartmentId": compartment,
            "description": text_of(body, "description"),
            "created": stamp(req.now),
        },
    )
    req.session.add(row)
    await req.session.flush()
    return reply(req, 200, topic_view(row, req.endpoint))


async def get_topic(req: Req) -> Response:
    row = await topic_row(req, req.args["topicId"])
    return reply(req, 200, topic_view(row, req.endpoint))


async def list_topics(req: Req) -> Response:
    refuse_sorting(req)
    limit = limit_of(req)
    q = req.query
    query = select(CloudTopic).where(
        CloudTopic.cloud == CLOUD,
        CloudTopic.scope == req.scope,
        prefix_clause(CloudTopic.name, req.caller.queue_prefix),
        CloudTopic.name > after_of(req),
    )
    if "name" in q:
        query = query.where(CloudTopic.name == q["name"])
    if "id" in q:
        query = query.where(CloudTopic.settings["ocid"].astext == q["id"])
    if "compartmentId" in q:
        query = query.where(CloudTopic.settings["compartmentId"].astext == q["compartmentId"])
    if q.get("lifecycleState", "ACTIVE") != "ACTIVE":
        query = query.where(false())
    found = await req.session.execute(query.order_by(CloudTopic.name).limit(limit + 1))
    shown, headers = page(list(found.scalars()), lambda row: row.name, limit)
    return reply(req, 200, {"items": [topic_view(row, req.endpoint) for row in shown]}, headers)


async def update_topic(req: Req) -> Response:
    row = await topic_row(req, req.args["topicId"])
    if "description" not in req.body:
        raise invalid("description is required.")
    row.settings = {**row.settings, "description": text_of(req.body, "description")}
    return reply(req, 200, topic_view(row, req.endpoint))


async def delete_topic(req: Req) -> Response:
    row = await topic_row(req, req.args["topicId"])
    await req.session.delete(row)
    return reply(req, 204)


async def change_topic_compartment(req: Req) -> Response:
    row = await topic_row(req, req.args["topicId"])
    compartment = _compartment(text_of(req.body, "compartmentId", required=True))
    row.settings = {**row.settings, "compartmentId": compartment}
    return reply(req, 204)
