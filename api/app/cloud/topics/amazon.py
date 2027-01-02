"""Amazon SNS: topics, subscriptions, and publishing, in SNS's own query shape.

SNS calls are form posts to `/`, as SQS calls are. They are told apart by the service in the
signature's credential scope (`.../sns/aws4_request`), which is in a header, so no body is read.
Three things are not signed: the certificate a signature is checked with, and the two links
SNS puts in its messages (confirm a subscription, and unsubscribe). Those are GET requests.

The operations are in amazon_topics.py and amazon_subs.py; amazon_publish.py publishes. What is
refused, with the reason, is in amazon_refused.py.
"""

import re
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import parse_qs
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.topics import amazon_form, amazon_notice, amazon_refused
from app.cloud.topics.amazon_common import Ask
from app.cloud.topics.amazon_publish import publish, publish_batch
from app.cloud.topics.amazon_subs import (
    confirm_subscription,
    get_subscription_attributes,
    list_subscriptions,
    list_subscriptions_by_topic,
    set_subscription_attributes,
    subscribe,
    unsubscribe,
)
from app.cloud.topics.amazon_topics import (
    create_topic,
    delete_topic,
    get_topic_attributes,
    list_tags_for_resource,
    list_topics,
    set_topic_attributes,
    tag_resource,
    untag_resource,
)

SNS_SCOPE = re.compile(r"Credential=[^/,]+/[^/,]+/[^/,]+/sns/aws4_request")
INTERNAL = Refused("InternalFailure", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
# The actions SNS sends as links, which need no signature.
LINKS = ("ConfirmSubscription", "Unsubscribe")
Handler = Callable[[Ask], Awaitable[dict[str, Any] | None]]

OPERATIONS: dict[str, Handler] = {
    "CreateTopic": create_topic,
    "DeleteTopic": delete_topic,
    "ListTopics": list_topics,
    "GetTopicAttributes": get_topic_attributes,
    "SetTopicAttributes": set_topic_attributes,
    "TagResource": tag_resource,
    "UntagResource": untag_resource,
    "ListTagsForResource": list_tags_for_resource,
    "Subscribe": subscribe,
    "ConfirmSubscription": confirm_subscription,
    "Unsubscribe": unsubscribe,
    "ListSubscriptions": list_subscriptions,
    "ListSubscriptionsByTopic": list_subscriptions_by_topic,
    "GetSubscriptionAttributes": get_subscription_attributes,
    "SetSubscriptionAttributes": set_subscription_attributes,
    "Publish": publish,
    "PublishBatch": publish_batch,
}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    if raw_path == amazon_notice.CERT_PATH:
        return True
    if raw_path != "/":
        return False
    if SNS_SCOPE.search(headers.get("authorization", "")) is not None:
        return True
    if "authorization" in headers:
        return False
    return parse_qs(query).get("Action", [""])[0] in LINKS


async def answer(call: Call) -> Response:
    request = call.request
    if request.method == "GET" and request.raw_path == amazon_notice.CERT_PATH:
        pem = await amazon_notice.certificate(call.session, call.settings)
        return Response(pem, media_type="application/x-pem-file")
    link = request.method == "GET" and "authorization" not in request.headers
    caller: Caller | None = None
    source = request.query
    if not link:
        caller = await auth.amazon_caller(call, "sns")  # raises Refused when the signature is wrong
        source = request.body.decode("latin-1")
    action, params = amazon_form.decode(source)
    refused = amazon_refused.refusal(action)
    if refused is not None:
        raise refused
    handler = OPERATIONS.get(action)
    if handler is None:
        raise Refused("InvalidAction", f"{escape(action)} is not an SNS action.", 400)
    result = await handler(Ask(call, caller, params))
    body = amazon_form.answer(action, result, request.request_id)
    return Response(body, media_type="text/xml")


def render(refused: Refused, request_id: str) -> Response:
    fault = "Receiver" if refused.status >= 500 else "Sender"
    body = (
        '<ErrorResponse xmlns="http://sns.amazonaws.com/doc/2010-03-31/">'
        f"<Error><Type>{fault}</Type><Code>{escape(refused.code)}</Code>"
        f"<Message>{escape(refused.message)}</Message></Error>"
        f"<RequestId>{request_id}</RequestId></ErrorResponse>"
    )
    return Response(body, refused.status, media_type="text/xml")
