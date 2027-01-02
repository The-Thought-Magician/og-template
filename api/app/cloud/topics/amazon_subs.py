"""SNS subscriptions: Subscribe, ConfirmSubscription, Unsubscribe, the lists and the attributes.

A subscription is one row of cloud_subscriptions. An SQS subscription is active at once, and
its messages go into the queue through messages.put. An http, https or email subscription waits
for its confirmation: nothing is sent to it before the endpoint confirms with the token.
"""

import json
import re
import secrets
from datetime import timedelta
from typing import Any
from uuid import uuid4

from sqlalchemy import select

from app.cloud import queues
from app.cloud.call import Refused
from app.cloud.topics import amazon_notice, amazon_policy, amazon_refused, push
from app.cloud.topics.amazon_common import (
    CLOUD,
    PAGE,
    Ask,
    check,
    flag,
    invalid,
    json_object,
    mapping,
    not_found,
    optional,
    page_token,
    required,
    stamp,
    subscription_arn,
    subscription_key,
    topic_arn,
    visible,
)
from app.cloud.topics.amazon_topics import fifo, find_topic, topic_of
from app.models import CloudSubscription, CloudTopic

SERVED = ("email", "email-json", "http", "https", "sqs")
RAW = ("http", "https", "sqs")
TOKEN_FOR = timedelta(days=2)
EMAIL = re.compile(r"[^\s@]+@[^\s@]+\.[^\s@]+")
SUB_KEYS = {
    "FilterPolicy": "filter",
    "FilterPolicyScope": "scope",
    "RawMessageDelivery": "raw",
    "RedrivePolicy": "redrive",
    "DeliveryPolicy": "delivery",
}


async def _check_endpoint(ask: Ask, topic: CloudTopic, protocol: str, endpoint: str) -> None:
    """The endpoint must be one this server can send to: a queue of this server, an https
    address, or an email address."""
    if protocol == "sqs":
        name = queues.name_in_arn(ask.settings, endpoint)
        queue = None if name is None else await queues.by_name(ask.session, name)
        if name is None or queue is None:
            raise invalid("The endpoint is not a queue of this server.")
        check(ask.caller, name)
        if queues.is_fifo(queue) != fifo(topic.name):
            raise invalid("A FIFO topic needs FIFO queues, and a standard topic standard queues.")
    elif protocol in ("http", "https"):
        try:
            scheme, *_ = push.split_url(endpoint, ask.settings.cloud_push_local)
        except push.PushRefused as error:
            raise invalid(str(error)) from None
        if scheme != protocol:
            raise invalid(f"The {protocol} protocol needs an {protocol} address.")
    elif not EMAIL.fullmatch(endpoint):
        raise invalid("The endpoint is not an email address.")


async def _redrive(ask: Ask, raw: str) -> str:
    """A dead letter policy names a standard queue of this server, which must exist."""
    target = json_object(raw, "RedrivePolicy").get("deadLetterTargetArn")
    name = queues.name_in_arn(ask.settings, target) if isinstance(target, str) else None
    if name is None:
        raise invalid("deadLetterTargetArn must be a queue of this server.")
    check(ask.caller, name)
    queue = await queues.by_name(ask.session, name)
    if queue is None or queues.is_fifo(queue):
        raise invalid("The dead letter queue must be a standard queue of this server.")
    return raw


async def sub_attribute(ask: Ask, name: str, value: str, protocol: str) -> tuple[str, Any]:
    """The setting a subscription attribute stands for, checked, and None when it is emptied."""
    if name in amazon_refused.SUBSCRIPTION:
        raise invalid(amazon_refused.SUBSCRIPTION[name])
    if name == "ReplayStatus":
        raise invalid("ReplayStatus is read-only.")
    key = SUB_KEYS.get(name)
    if key is None:
        raise invalid(f"{name} is not a subscription attribute.")
    if not value:
        return key, None
    if name == "FilterPolicy":
        return key, amazon_policy.filter_policy(value)
    if name == "FilterPolicyScope":
        if value not in amazon_policy.SCOPES:
            raise invalid("FilterPolicyScope is MessageAttributes or MessageBody.")
        return key, value
    if name == "RawMessageDelivery":
        if value not in ("true", "false"):
            raise invalid("RawMessageDelivery is true or false.")
        if value == "true" and protocol not in RAW:
            raise invalid("Raw message delivery is for http, https and sqs.")
        return key, value == "true"
    if name == "DeliveryPolicy":
        if protocol not in ("http", "https"):
            raise invalid("DeliveryPolicy is for http and https.")
        return key, amazon_policy.delivery_policy(value)
    return key, await _redrive(ask, value)


def _arn_or_pending(ask: Ask, name: str, row: CloudSubscription, return_arn: bool) -> str:
    if row.state == "active" or return_arn:
        return subscription_arn(ask.settings, name, row.id)
    return "pending confirmation"


async def _confirm(ask: Ask, topic: CloudTopic, row: CloudSubscription, token: str) -> None:
    """Sends the confirmation to the endpoint. Nothing else goes to it until it confirms."""
    arn = topic_arn(ask.settings, topic.name)
    message_id = str(uuid4())
    body = await amazon_notice.confirmation(
        ask.session,
        ask.settings,
        topic_arn=arn,
        token=token,
        message_id=message_id,
        timestamp=stamp(ask.now),
    )
    if row.protocol == "email":
        text = f"{amazon_notice.CONFIRM_TEXT.format(arn=arn)}\n{body['SubscribeURL']}"
    else:
        text = json.dumps(body)
    request: dict[str, Any] = {"email": row.endpoint, "subject": "Subscription confirmation"}
    if not row.protocol.startswith("email"):
        headers = amazon_notice.headers(
            "SubscriptionConfirmation",
            message_id,
            arn,
            subscription_arn(ask.settings, topic.name, row.id),
            amazon_policy.DEFAULT_TYPE,
        )
        request = {"method": "POST", "url": row.endpoint, "headers": headers}
    await push.enqueue(
        ask.session,
        cloud=CLOUD,
        request=request,
        body=text.encode(),
        retry=amazon_policy.retry_of(None),
        answers=amazon_policy.ANSWERS,
        settings=ask.settings,
        now=ask.now,
        subscription_id=row.id,
    )


async def subscribe(ask: Ask) -> dict[str, Any]:
    params = ask.params
    topic = await topic_of(ask, required(params, "TopicArn"))
    protocol = required(params, "Protocol")
    if protocol in amazon_refused.PROTOCOLS:
        raise invalid(amazon_refused.PROTOCOLS[protocol])
    if protocol not in SERVED:
        raise invalid(f"Protocol {protocol} is not one SNS has.")
    endpoint = required(params, "Endpoint")
    await _check_endpoint(ask, topic, protocol, endpoint)
    settings: dict[str, Any] = {}
    for name, value in mapping(params, "Attributes").items():
        if not isinstance(value, str):
            raise invalid(f"{name} must be text.")
        key, stored = await sub_attribute(ask, name, value, protocol)
        if stored is not None:
            settings[key] = stored
    return_arn = flag(params, "ReturnSubscriptionArn")
    existing = await ask.session.scalar(
        select(CloudSubscription).where(
            CloudSubscription.topic_id == topic.id,
            CloudSubscription.protocol == protocol,
            CloudSubscription.endpoint == endpoint,
        )
    )
    if existing is not None:
        return {"SubscriptionArn": _arn_or_pending(ask, topic.name, existing, return_arn)}
    state = "active" if protocol == "sqs" else "pending"
    row = CloudSubscription(
        cloud=CLOUD,
        topic_id=topic.id,
        protocol=protocol,
        endpoint=endpoint,
        state=state,
        settings=settings,
    )
    ask.session.add(row)
    await ask.session.flush()
    if state == "pending":
        token = secrets.token_hex(100)
        row.token = token
        row.token_until = ask.now + TOKEN_FOR
        try:
            await _confirm(ask, topic, row, token)
        except push.PushRefused as error:
            raise invalid(str(error)) from None
    return {"SubscriptionArn": _arn_or_pending(ask, topic.name, row, return_arn)}


async def confirm_subscription(ask: Ask) -> dict[str, Any]:
    topic = await topic_of(ask, required(ask.params, "TopicArn"))
    token = required(ask.params, "Token")
    row = await ask.session.scalar(
        select(CloudSubscription).where(
            CloudSubscription.topic_id == topic.id,
            CloudSubscription.token == token,
            CloudSubscription.state == "pending",
        )
    )
    if row is None:
        raise invalid("The token is not valid for this topic.")
    if row.token_until is None or row.token_until < ask.now:
        raise invalid("The token has expired.")
    # A confirmation sent with a signature makes the subscription's later Unsubscribe signed too.
    row.settings = {
        **row.settings,
        "authenticated": ask.caller is not None,
        "auth_unsub": flag(ask.params, "AuthenticateOnUnsubscribe"),
    }
    row.state = "active"
    row.token = None
    row.token_until = None
    return {"SubscriptionArn": subscription_arn(ask.settings, topic.name, row.id)}


async def _subscription_of(
    ask: Ask, arn: str, *, lock: bool = False
) -> tuple[CloudSubscription, CloudTopic]:
    name, sub_id = subscription_key(ask.settings, arn)
    check(ask.caller, name)
    topic = await find_topic(ask.session, name)
    row = None
    if topic is not None:
        row = await ask.session.get(CloudSubscription, sub_id, with_for_update=lock)
    if topic is None or row is None or row.topic_id != topic.id:
        raise not_found("subscription")
    return row, topic


async def unsubscribe(ask: Ask) -> None:
    row, _ = await _subscription_of(ask, required(ask.params, "SubscriptionArn"), lock=True)
    if ask.caller is None and row.settings.get("auth_unsub"):
        raise Refused("AuthorizationError", "This subscription needs a signed Unsubscribe.", 403)
    await ask.session.delete(row)
    return None


def _listing(ask: Ask, row: CloudSubscription, name: str) -> dict[str, str]:
    arn = "PendingConfirmation"
    if row.state != "pending":
        arn = subscription_arn(ask.settings, name, row.id)
    return {
        "SubscriptionArn": arn,
        "Owner": ask.settings.cloud_account_id,
        "Protocol": row.protocol,
        "Endpoint": row.endpoint,
        "TopicArn": topic_arn(ask.settings, name),
    }


async def _page(ask: Ask, clauses: list[Any]) -> dict[str, Any]:
    after = page_token(ask.params)
    query = (
        select(CloudSubscription, CloudTopic.name)
        .join(CloudTopic, CloudSubscription.topic_id == CloudTopic.id)
        .where(*clauses, CloudSubscription.id > after)
        .order_by(CloudSubscription.id)
        .limit(PAGE + 1)
    )
    rows = list((await ask.session.execute(query)).all())
    more = len(rows) > PAGE
    rows = rows[:PAGE]
    result: dict[str, Any] = {"Subscriptions": [_listing(ask, row, name) for row, name in rows]}
    if more:
        result["NextToken"] = str(rows[-1][0].id)
    return result


async def list_subscriptions(ask: Ask) -> dict[str, Any]:
    clauses = [
        CloudTopic.cloud == CLOUD,
        CloudTopic.scope == "",
        visible(ask.caller, CloudTopic.name),
    ]
    return await _page(ask, clauses)


async def list_subscriptions_by_topic(ask: Ask) -> dict[str, Any]:
    topic = await topic_of(ask, required(ask.params, "TopicArn"))
    return await _page(ask, [CloudSubscription.topic_id == topic.id])


def _tf(value: bool) -> str:
    return "true" if value else "false"


async def get_subscription_attributes(ask: Ask) -> dict[str, Any]:
    row, topic = await _subscription_of(ask, required(ask.params, "SubscriptionArn"))
    cfg = row.settings
    view: dict[str, str] = {
        "ConfirmationWasAuthenticated": _tf(cfg.get("authenticated", False)),
        "Endpoint": row.endpoint,
        "Owner": ask.settings.cloud_account_id,
        "PendingConfirmation": _tf(row.state == "pending"),
        "Protocol": row.protocol,
        "RawMessageDelivery": _tf(cfg.get("raw", False)),
        "SubscriptionArn": subscription_arn(ask.settings, topic.name, row.id),
        "TopicArn": topic_arn(ask.settings, topic.name),
    }
    for key, attribute in (
        ("filter", "FilterPolicy"),
        ("scope", "FilterPolicyScope"),
        ("redrive", "RedrivePolicy"),
        ("delivery", "DeliveryPolicy"),
    ):
        if key in cfg:
            view[attribute] = str(cfg[key])
    return {"Attributes": view}


async def set_subscription_attributes(ask: Ask) -> None:
    row, _ = await _subscription_of(ask, required(ask.params, "SubscriptionArn"), lock=True)
    name = required(ask.params, "AttributeName")
    value = optional(ask.params, "AttributeValue") or ""
    key, stored = await sub_attribute(ask, name, value, row.protocol)
    settings = dict(row.settings)
    if stored is None:
        settings.pop(key, None)
    else:
        settings[key] = stored
    row.settings = settings
    return None
