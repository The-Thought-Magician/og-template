"""Oracle Queue and Notifications. The request decides the part by its path: `/20210201/` is Queue,
`/20181201/` is Notifications. Both are the same Oracle sign-in and the same error shape.

Each address is one route: its method, its pattern, its handler, and whether the call is signed.
The signed calls are checked first (`auth.oracle_caller`); the confirmation and unsubscription
links are opened by the endpoint with only a token, and the certificate is public.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from urllib.parse import parse_qsl

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.topics import (
    oracle_groups,
    oracle_messages,
    oracle_push,
    oracle_queues,
    oracle_subs,
    oracle_topics,
    oracle_work,
)
from app.cloud.topics.oracle_shape import Req, args_of, decode_json, invalid

QUEUE = "/20210201"
NOTIFY = "/20181201"
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
Handler = Callable[[Req], Awaitable[Response]]


@dataclass(frozen=True)
class Route:
    method: str
    pattern: re.Pattern[str]
    handler: Handler
    signed: bool


def _route(method: str, template: str, handler: Handler, signed: bool = True) -> Route:
    """`{name}` in the template is one path part; every other character is itself."""
    regex = ""
    for part in re.split(r"(\{\w+\})", template):
        if part.startswith("{") and part.endswith("}"):
            regex += f"(?P<{part[1:-1]}>[^/]+)"
        else:
            regex += re.escape(part)
    return Route(method, re.compile(regex), handler, signed)


ROUTES: tuple[Route, ...] = (
    _route("POST", f"{QUEUE}/queues", oracle_queues.create_queue),
    _route("GET", f"{QUEUE}/queues", oracle_queues.list_queues),
    _route("GET", f"{QUEUE}/queues/{{queueId}}", oracle_queues.get_queue),
    _route("PUT", f"{QUEUE}/queues/{{queueId}}", oracle_queues.update_queue),
    _route("DELETE", f"{QUEUE}/queues/{{queueId}}", oracle_queues.delete_queue),
    _route("POST", f"{QUEUE}/queues/{{queueId}}/actions/purge", oracle_queues.purge_queue),
    _route(
        "POST",
        f"{QUEUE}/queues/{{queueId}}/actions/changeCompartment",
        oracle_queues.change_queue_compartment,
    ),
    _route("POST", f"{QUEUE}/consumerGroups", oracle_groups.create_consumer_group),
    _route("GET", f"{QUEUE}/consumerGroups", oracle_groups.list_consumer_groups),
    _route("GET", f"{QUEUE}/consumerGroups/{{consumerGroupId}}", oracle_groups.get_consumer_group),
    _route(
        "PUT", f"{QUEUE}/consumerGroups/{{consumerGroupId}}", oracle_groups.update_consumer_group
    ),
    _route(
        "DELETE", f"{QUEUE}/consumerGroups/{{consumerGroupId}}", oracle_groups.delete_consumer_group
    ),
    _route("GET", f"{QUEUE}/workRequests", oracle_work.list_work_requests),
    _route("GET", f"{QUEUE}/workRequests/{{workRequestId}}", oracle_work.get_work_request),
    _route(
        "GET", f"{QUEUE}/workRequests/{{workRequestId}}/logs", oracle_work.get_work_request_logs
    ),
    _route(
        "GET", f"{QUEUE}/workRequests/{{workRequestId}}/errors", oracle_work.get_work_request_errors
    ),
    _route("POST", f"{QUEUE}/queues/{{queueId}}/messages", oracle_messages.put_messages),
    _route("GET", f"{QUEUE}/queues/{{queueId}}/messages", oracle_messages.get_messages),
    _route(
        "PUT", f"{QUEUE}/queues/{{queueId}}/messages/{{receipt}}", oracle_messages.update_message
    ),
    _route(
        "DELETE", f"{QUEUE}/queues/{{queueId}}/messages/{{receipt}}", oracle_messages.delete_message
    ),
    _route(
        "POST",
        f"{QUEUE}/queues/{{queueId}}/messages/actions/updateMessages",
        oracle_messages.update_messages,
    ),
    _route(
        "POST",
        f"{QUEUE}/queues/{{queueId}}/messages/actions/deleteMessages",
        oracle_messages.delete_messages,
    ),
    _route("GET", f"{QUEUE}/queues/{{queueId}}/stats", oracle_messages.get_stats),
    _route("GET", f"{QUEUE}/queues/{{queueId}}/channels", oracle_messages.list_channels),
    _route("POST", f"{NOTIFY}/topics", oracle_topics.create_topic),
    _route("GET", f"{NOTIFY}/topics", oracle_topics.list_topics),
    _route("GET", f"{NOTIFY}/topics/{{topicId}}", oracle_topics.get_topic),
    _route("PUT", f"{NOTIFY}/topics/{{topicId}}", oracle_topics.update_topic),
    _route("DELETE", f"{NOTIFY}/topics/{{topicId}}", oracle_topics.delete_topic),
    _route(
        "POST",
        f"{NOTIFY}/topics/{{topicId}}/actions/changeCompartment",
        oracle_topics.change_topic_compartment,
    ),
    _route("POST", f"{NOTIFY}/topics/{{topicId}}/messages", oracle_subs.publish_message),
    _route("POST", f"{NOTIFY}/subscriptions", oracle_subs.create_subscription),
    _route("GET", f"{NOTIFY}/subscriptions", oracle_subs.list_subscriptions),
    _route("GET", f"{NOTIFY}/subscriptions/{{subscriptionId}}", oracle_subs.get_subscription),
    _route("PUT", f"{NOTIFY}/subscriptions/{{subscriptionId}}", oracle_subs.update_subscription),
    _route("DELETE", f"{NOTIFY}/subscriptions/{{subscriptionId}}", oracle_subs.delete_subscription),
    _route(
        "POST",
        f"{NOTIFY}/subscriptions/{{subscriptionId}}/actions/changeCompartment",
        oracle_subs.change_subscription_compartment,
    ),
    _route(
        "POST",
        f"{NOTIFY}/subscriptions/{{subscriptionId}}/resendConfirmation",
        oracle_subs.resend_confirmation,
    ),
    _route(
        "GET",
        f"{NOTIFY}/subscriptions/{{subscriptionId}}/confirmation",
        oracle_subs.confirm_subscription,
        signed=False,
    ),
    _route(
        "GET",
        f"{NOTIFY}/subscriptions/{{subscriptionId}}/unsubscription",
        oracle_subs.unsubscribe,
        signed=False,
    ),
    _route("GET", f"{NOTIFY}/certificates/{{name}}.pem", oracle_push.certificate, signed=False),
)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith((f"{QUEUE}/", f"{NOTIFY}/"))


def _query(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        if name in found:
            raise invalid("A query parameter is repeated.")
        found[name] = value
    return found


async def answer(call: Call) -> Response:
    request = call.request
    other_method = False
    for route in ROUTES:
        match = route.pattern.fullmatch(request.raw_path)
        if match is None:
            continue
        if route.method != request.method:
            other_method = True
            continue
        who = await auth.oracle_caller(call) if route.signed else None
        body = decode_json(request.body)
        req = Req(call, who, args_of(match.groupdict()), _query(request.query), body)
        return await route.handler(req)
    if other_method:
        raise Refused("MethodNotAllowed", "This method is not allowed on this address.", 405)
    raise Refused("NotFound", "There is no such operation.", 404)


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )
