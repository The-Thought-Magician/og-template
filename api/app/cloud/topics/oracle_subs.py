"""Oracle Notifications' subscriptions, their confirmation, and publish.

A subscription to an https address or an email waits for its confirmation: until the endpoint
gives the token back, it gets nothing. The token lasts three days, and `resendConfirmation` makes
a new one. Publish sends one push to each active subscription of the topic.

SMS, Slack, PagerDuty and function subscriptions are refused, because their delivery needs the
cloud's own services, which this server does not have.
"""

import json
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.auth import public_url
from app.cloud.call import Refused
from app.cloud.topics import push, signing
from app.cloud.topics.oracle_push import SIGN_NAME, confirmation, notification
from app.cloud.topics.oracle_shape import (
    CLOUD,
    CONFIRM_DAYS,
    DEFAULT_DELIVERY_MS,
    MAX_DELIVERY_MS,
    MAX_TOPIC_MESSAGE,
    Req,
    after_of,
    epoch_ms,
    invalid,
    limit_of,
    new_id,
    new_token,
    not_found,
    page,
    precondition,
    prefix_clause,
    reply,
    stamp,
    subscription_row,
    text_of,
    topic_row,
)
from app.models import CloudSubscription, CloudTopic

PROTOCOLS = ("HTTPS", "CUSTOM_HTTPS", "EMAIL")
REFUSED = {
    "SMS": "SMS subscriptions are not built in this server.",
    "ORACLE_FUNCTIONS": "Function subscriptions are not built in this server.",
    "PAGERDUTY": "PagerDuty subscriptions are not built in this server.",
    "SLACK": "Slack subscriptions are not built in this server.",
}
STATES = {"pending": "PENDING", "active": "ACTIVE"}


def _policy(milliseconds: int = DEFAULT_DELIVERY_MS) -> dict[str, Any]:
    return {"backoffRetryPolicy": {"policyType": "EXPONENTIAL", "maxRetryDuration": milliseconds}}


def policy_of(raw: object) -> dict[str, Any]:
    """A delivery policy sent as a JSON string, checked to be one this server keeps."""
    if not isinstance(raw, str):
        raise invalid("deliveryPolicy must be a JSON string.")
    try:
        loaded: object = json.loads(raw)
    except ValueError:
        raise invalid("deliveryPolicy is not valid JSON.") from None
    backoff = loaded.get("backoffRetryPolicy") if isinstance(loaded, dict) else None
    if not isinstance(backoff, dict) or backoff.get("policyType") != "EXPONENTIAL":
        raise invalid("deliveryPolicy must hold an EXPONENTIAL backoffRetryPolicy.")
    duration = backoff.get("maxRetryDuration")
    if isinstance(duration, bool) or not isinstance(duration, int):
        raise invalid("maxRetryDuration must be a whole number of milliseconds.")
    if not 1 <= duration <= MAX_DELIVERY_MS:
        raise invalid(f"maxRetryDuration must be from 1 to {MAX_DELIVERY_MS} milliseconds.")
    return _policy(duration)


def sub_view(sub: CloudSubscription, topic_ocid: str, *, summary: bool) -> dict[str, Any]:
    s = sub.settings
    policy = s["deliveryPolicy"]
    view: dict[str, Any] = {
        "id": s["ocid"],
        "topicId": topic_ocid,
        "protocol": sub.protocol,
        "endpoint": sub.endpoint,
        "lifecycleState": STATES.get(sub.state, "DELETED"),
        "compartmentId": s["compartmentId"],
        "createdTime": s["createdTime"],
        "deliveryPolicy": policy if summary else json.dumps(policy),
    }
    if s.get("metadata") is not None:
        view["metadata"] = s["metadata"]
    return view


async def _own(req: Req, subscription_id: str) -> tuple[CloudSubscription, CloudTopic]:
    found = await subscription_row(req.session, subscription_id, req.scope)
    if found is None or not req.caller.may_use_queue(found[1].name):
        raise not_found()
    return found


def _confirm_url(req: Req, sub: CloudSubscription, token: str) -> str:
    base = public_url(req.call.settings)
    return (
        f"{base}/20181201/subscriptions/{sub.settings['ocid']}/confirmation"
        f"?token={token}&protocol={sub.protocol}"
    )


async def _ask_confirmation(req: Req, sub: CloudSubscription, topic: CloudTopic) -> None:
    """A new confirmation token, valid for three days, and its push to the endpoint."""
    token = new_token()
    sub.token = token
    sub.token_until = req.now + timedelta(days=CONFIRM_DAYS)
    url = _confirm_url(req, sub, token)
    await confirmation(req.session, req.call.settings, req.now, sub, topic, url)


async def create_subscription(req: Req) -> Response:
    body = req.body
    topic_id = text_of(body, "topicId", required=True) or ""
    compartment = text_of(body, "compartmentId", required=True) or ""
    protocol = text_of(body, "protocol", required=True) or ""
    endpoint = text_of(body, "endpoint", required=True) or ""
    if protocol in REFUSED:
        raise invalid(REFUSED[protocol])
    if protocol not in PROTOCOLS:
        raise invalid("protocol must be one of CUSTOM_HTTPS, EMAIL and HTTPS.")
    if not compartment.startswith("ocid1."):
        raise invalid("compartmentId must be an OCID.")
    topic = await topic_row(req, topic_id)
    if protocol == "EMAIL":
        if not req.call.settings.cloud_topic_email:
            raise invalid(push.NO_MAIL)
        if "@" not in endpoint or " " in endpoint:
            raise invalid("endpoint must be an email address.")
    else:
        _https_endpoint(req, endpoint)
    sub = CloudSubscription(
        cloud=CLOUD,
        topic_id=topic.id,
        protocol=protocol,
        endpoint=endpoint,
        state="pending",
        settings={
            "ocid": new_id("onssubscription"),
            "compartmentId": compartment,
            "deliveryPolicy": _policy(),
            "createdTime": epoch_ms(req.now),
            "unsubscribeToken": new_token(),
            "metadata": text_of(body, "metadata"),
        },
    )
    req.session.add(sub)
    await req.session.flush()
    await _ask_confirmation(req, sub, topic)
    return reply(req, 200, sub_view(sub, topic.settings["ocid"], summary=False))


def _https_endpoint(req: Req, endpoint: str) -> None:
    try:
        push.split_url(endpoint, req.call.settings.cloud_push_local)
    except push.PushRefused as refused:
        raise invalid(str(refused)) from None


async def get_subscription(req: Req) -> Response:
    sub, topic = await _own(req, req.args["subscriptionId"])
    return reply(req, 200, sub_view(sub, topic.settings["ocid"], summary=False))


async def list_subscriptions(req: Req) -> Response:
    limit = limit_of(req)
    q = req.query
    query = (
        select(CloudSubscription, CloudTopic)
        .join(CloudTopic, CloudSubscription.topic_id == CloudTopic.id)
        .where(
            CloudSubscription.cloud == CLOUD,
            CloudTopic.scope == req.scope,
            prefix_clause(CloudTopic.name, req.caller.queue_prefix),
            CloudSubscription.settings["ocid"].astext > after_of(req),
        )
    )
    if "topicId" in q:
        query = query.where(CloudTopic.settings["ocid"].astext == q["topicId"])
    if "id" in q:
        query = query.where(CloudSubscription.settings["ocid"].astext == q["id"])
    if "compartmentId" in q:
        query = query.where(
            CloudSubscription.settings["compartmentId"].astext == q["compartmentId"]
        )
    found = await req.session.execute(
        query.order_by(CloudSubscription.settings["ocid"].astext).limit(limit + 1)
    )
    pairs = [(row[0], row[1]) for row in found.all()]
    shown, headers = page(pairs, lambda pair: str(pair[0].settings["ocid"]), limit)
    items = [sub_view(sub, topic.settings["ocid"], summary=True) for sub, topic in shown]
    return reply(req, 200, {"items": items}, headers)


async def update_subscription(req: Req) -> Response:
    precondition(req)
    sub, _topic = await _own(req, req.args["subscriptionId"])
    raw = req.body.get("deliveryPolicy")
    if raw is not None:
        policy = policy_of(raw)
        sub.settings = {**sub.settings, "deliveryPolicy": policy}
    # The answer is the request model, as the official client reads it.
    return reply(req, 200, {"deliveryPolicy": raw})


async def delete_subscription(req: Req) -> Response:
    precondition(req)
    sub, _topic = await _own(req, req.args["subscriptionId"])
    await req.session.delete(sub)
    return reply(req, 204)


async def change_subscription_compartment(req: Req) -> Response:
    sub, _topic = await _own(req, req.args["subscriptionId"])
    compartment = text_of(req.body, "compartmentId", required=True) or ""
    if not compartment.startswith("ocid1."):
        raise invalid("compartmentId must be an OCID.")
    sub.settings = {**sub.settings, "compartmentId": compartment}
    return reply(req, 204)


async def resend_confirmation(req: Req) -> Response:
    sub, topic = await _own(req, req.args["subscriptionId"])
    if sub.state != "pending":
        raise invalid("The subscription is not waiting for its confirmation.")
    await _ask_confirmation(req, sub, topic)
    return reply(req, 204)


async def _plain_token(req: Req, kind: str) -> tuple[CloudSubscription, CloudTopic]:
    """The unsigned links of a subscription: the token is the proof, not a signature."""
    found = await subscription_row(req.session, req.args["subscriptionId"], None)
    if found is None or found[0].state == "deleted":
        raise Refused("NotFound", "There is no such subscription.", 404)
    sub, topic = found
    token = req.query.get("token")
    if kind == "confirm":
        valid = (
            token is not None
            and token == sub.token
            and sub.token_until is not None
            and sub.token_until > req.now
        )
    else:
        valid = token is not None and token == sub.settings.get("unsubscribeToken")
    if not valid or req.query.get("protocol") != sub.protocol:
        raise invalid("The token is not valid, or it has run out.")
    return sub, topic


async def confirm_subscription(req: Req) -> Response:
    sub, topic = await _plain_token(req, "confirm")
    if sub.state == "pending":
        sub.state = "active"
    unsubscribe = (
        f"{public_url(req.call.settings)}/20181201/subscriptions/{sub.settings['ocid']}"
        f"/unsubscription?token={sub.settings['unsubscribeToken']}&protocol={sub.protocol}"
    )
    return reply(
        req,
        200,
        {
            "topicName": topic.name,
            "topicId": topic.settings["ocid"],
            "endpoint": sub.endpoint,
            "unsubscribeUrl": unsubscribe,
            "message": "You are subscribed.",
            "subscriptionId": sub.settings["ocid"],
        },
    )


async def unsubscribe(req: Req) -> Response:
    sub, _topic = await _plain_token(req, "unsubscribe")
    await req.session.delete(sub)
    return reply(req, 200, {"message": "You are unsubscribed."})


async def publish_message(req: Req) -> Response:
    topic = await topic_row(req, req.args["topicId"])
    message = text_of(req.body, "body", required=True) or ""
    title = text_of(req.body, "title") or ""
    kind = req.call.request.headers.get("messagetype", "RAW_TEXT")
    if kind not in ("RAW_TEXT", "JSON"):
        raise invalid("messageType must be RAW_TEXT or JSON.")
    data = message.encode()
    if len(data) > MAX_TOPIC_MESSAGE:
        raise invalid("A message is larger than 64 KB.")
    message_id = str(uuid.uuid4())
    session = req.session
    private = await signing.private_key(session, req.call.settings, SIGN_NAME)
    active = await session.execute(
        select(CloudSubscription).where(
            CloudSubscription.topic_id == topic.id, CloudSubscription.state == "active"
        )
    )
    for sub in active.scalars():
        await notification(
            session,
            req.call.settings,
            req.now,
            sub,
            topic,
            body=data,
            title=title,
            message_id=message_id,
            kind=kind,
            private=private,
        )
    return reply(req, 200, {"messageId": message_id, "timeStamp": stamp(req.now)})
