"""Amazon SNS: the form, the sign-in, topics, subscriptions and the refusals, over the server's own
routes. The background loop is not started, so nothing is pushed unless a test sends it."""

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode
from xml.etree import ElementTree

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.auth import add_key
from app.cloud.call import Refused
from app.cloud.server import create_app
from app.cloud.topics import amazon, amazon_form
from app.config import Settings
from app.models import CloudSubscription, CloudTopic
from tests.reset import empty_tables

from .conftest import SECRET, Aws, arn

Sessions = async_sessionmaker[AsyncSession]
HTTPS = "https://93.184.216.34/hook"


def topic_arn(name: str) -> str:
    return f"arn:aws:sns:us-east-1:000000000000:{name}"


def encode(params: dict[str, Any]) -> dict[str, str]:
    """Flattens Python values into SNS's form: lists are member.N, maps are entry.N."""
    found: dict[str, str] = {}
    for name, value in params.items():
        _put(found, name, value)
    return found


def _put(found: dict[str, str], key: str, value: Any) -> None:
    last = key.rpartition(".")[2]
    if value is None:
        return
    if isinstance(value, bool):
        found[key] = "true" if value else "false"
    elif isinstance(value, str):
        found[key] = value
    elif isinstance(value, list):
        for index, item in enumerate(value, 1):
            _put(found, f"{key}.member.{index}", item)
    elif isinstance(value, dict) and last in ("Attributes", "MessageAttributes"):
        for index, (name, item) in enumerate(value.items(), 1):
            if last == "MessageAttributes":
                _put(found, f"{key}.entry.{index}.Name", name)
                _put(found, f"{key}.entry.{index}.Value", item)
            else:
                found[f"{key}.entry.{index}.key"] = name
                found[f"{key}.entry.{index}.value"] = item
    elif isinstance(value, dict):
        for name, item in value.items():
            _put(found, f"{key}.{name}", item)


@dataclass
class Sns:
    aws: Aws
    sessions: Sessions
    settings: Settings

    def as_key(self, key: str, secret: str) -> "Sns":
        return Sns(Aws(self.aws.http, key, secret), self.sessions, self.settings)

    async def call(self, action: str, **params: Any) -> tuple[int, ElementTree.Element]:
        form = encode({"Action": action, "Version": "2010-03-31", **params})
        headers = {"content-type": "application/x-www-form-urlencoded; charset=utf-8"}
        response = await self.aws.send("POST", "/", urlencode(form).encode(), headers, "sns")
        root = ElementTree.fromstring(response.content)
        for node in root.iter():
            node.tag = node.tag.split("}")[-1]
        return response.status_code, root

    async def ok(self, action: str, **params: Any) -> ElementTree.Element:
        status, root = await self.call(action, **params)
        assert status == 200, root.findtext("Error/Message")
        return root

    async def code(self, action: str, **params: Any) -> str:
        status, root = await self.call(action, **params)
        assert status >= 400
        return root.findtext("Error/Code") or ""


def entries_of(root: ElementTree.Element) -> dict[str, str]:
    pairs = root.iter("entry")
    return {entry.findtext("key") or "": entry.findtext("value") or "" for entry in pairs}


async def pending_token(sns: Sns, topic: str) -> str:
    async with sns.sessions() as session:
        row = await session.scalar(
            select(CloudSubscription)
            .join(CloudTopic, CloudSubscription.topic_id == CloudTopic.id)
            .where(CloudTopic.name == topic, CloudSubscription.state == "pending")
        )
    assert row is not None and row.token is not None
    return row.token


@pytest.fixture
async def sns(tables: None, cloud_settings: Settings) -> AsyncIterator[Sns]:
    """The server without its background loop: a test that wants a push sends it itself."""
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
        await add_key(session, SECRET, "", "", "test-key", "test-key-secret")
        await add_key(session, SECRET, "app-", "app-", "test-limited", "test-limited-secret")
        await add_key(session, SECRET, None, None, "test-none", "test-none-secret")
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Sns(Aws(http), app.state.sessions, cloud_settings)


# The form, the answer and the routes ----------------------------------------------------------


def test_the_form_reads_lists_and_maps() -> None:
    action, params = amazon_form.decode(
        "Action=Subscribe&Version=2010-03-31&Attributes.entry.1.key=A"
        "&Attributes.entry.1.value=b&Tags.member.1.Key=k&Tags.member.1.Value=v"
        "&AWSAccountId.member.1=5&AWSAccountId.member.2=6"
    )
    assert action == "Subscribe"
    assert params == {
        "Attributes": {"A": "b"},
        "Tags": [{"Key": "k", "Value": "v"}],
        "AWSAccountId": ["5", "6"],
    }


@pytest.mark.parametrize(
    "form",
    [
        "Action=A&X=1&X=2",
        "Action=A&X=%00",
        "Action=A&Tags.member.x=1",
        "Action=A&Tags=1&Tags.member.1=2",
        "Action=A&Attributes.entry.1.key=A",
        "X=1",
    ],
)
def test_bad_forms_are_refused(form: str) -> None:
    with pytest.raises(Refused):
        amazon_form.decode(form)


def test_the_answer_is_sns_xml() -> None:
    body = amazon_form.answer("GetTopicAttributes", {"Attributes": {"A": "1"}}, "r1")
    assert "<Attributes><entry><key>A</key><value>1</value></entry></Attributes>" in body
    assert "<RequestId>r1</RequestId>" in body
    assert "Result" not in amazon_form.answer("DeleteTopic", None, "r2")


def test_sns_calls_and_links_are_claimed_and_sqs_is_not() -> None:
    scope = "AWS4-HMAC-SHA256 Credential=K/20270101/us-east-1/{}/aws4_request"
    sns_scope = {"authorization": scope.format("sns")}
    sqs_scope = {"authorization": scope.format("sqs")}
    assert amazon.matches("/", "", sns_scope)
    assert not amazon.matches("/", "", sqs_scope)
    assert not amazon.matches("/x", "", sns_scope)
    assert amazon.matches("/sns/certificate.pem", "", {})
    assert amazon.matches("/", "Action=Unsubscribe&SubscriptionArn=x", {})
    assert not amazon.matches("/", "Action=SendMessage", {})
    assert not amazon.matches("/", "Action=Unsubscribe", {"authorization": "Bearer t"})


async def test_unknown_keys_and_wrong_secrets_are_refused(sns: Sns) -> None:
    assert await sns.as_key("nobody", "x").code("ListTopics") == "InvalidClientTokenId"
    assert await sns.as_key("test-key", "wrong").code("ListTopics") == "SignatureDoesNotMatch"


async def test_the_signing_certificate_is_served_as_pem(sns: Sns) -> None:
    response = await sns.aws.http.get("/sns/certificate.pem")
    assert response.status_code == 200
    assert response.text.startswith("-----BEGIN CERTIFICATE-----")


async def test_a_key_with_no_rights_sees_no_topics(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="orders")
    root = await sns.as_key("test-none", "test-none-secret").ok("ListTopics")
    assert root.findall("ListTopicsResult/Topics/member") == []


# Topics ---------------------------------------------------------------------------------------


async def test_create_topic_is_idempotent_and_refuses_other_attributes(sns: Sns) -> None:
    first = await sns.ok("CreateTopic", Name="orders", Attributes={"DisplayName": "Orders"})
    again = await sns.ok("CreateTopic", Name="orders", Attributes={"DisplayName": "Orders"})
    assert first.findtext("CreateTopicResult/TopicArn") == topic_arn("orders")
    assert again.findtext("CreateTopicResult/TopicArn") == topic_arn("orders")
    other = {"Attributes": {"DisplayName": "Other"}, "Name": "orders"}
    assert await sns.code("CreateTopic", **other) == "InvalidParameter"


async def test_topic_names_and_fifo_attributes_are_checked(sns: Sns) -> None:
    assert await sns.code("CreateTopic", Name="bad name") == "InvalidParameter"
    assert await sns.code("CreateTopic", Name="x" * 257) == "InvalidParameter"
    plain = {"Name": "plain", "Attributes": {"ContentBasedDeduplication": "true"}}
    assert await sns.code("CreateTopic", **plain) == "InvalidParameter"
    made = await sns.ok("CreateTopic", Name="orders.fifo")
    assert made.findtext("CreateTopicResult/TopicArn") == topic_arn("orders.fifo")


async def test_list_topics_pages_and_a_key_sees_only_its_names(sns: Sns) -> None:
    for index in range(101):
        await sns.ok("CreateTopic", Name=f"t{index:03d}")
    await sns.ok("CreateTopic", Name="app-orders")
    first = await sns.ok("ListTopics")
    assert len(first.findall("ListTopicsResult/Topics/member")) == 100
    token = first.findtext("ListTopicsResult/NextToken")
    assert token is not None
    second = await sns.ok("ListTopics", NextToken=token)
    assert len(second.findall("ListTopicsResult/Topics/member")) == 2
    assert second.findtext("ListTopicsResult/NextToken") is None
    limited = sns.as_key("test-limited", "test-limited-secret")
    seen = await limited.ok("ListTopics")
    assert [m.findtext("TopicArn") for m in seen.iter("member")] == [topic_arn("app-orders")]
    assert await limited.code("CreateTopic", Name="orders") == "AuthorizationError"


async def test_topic_attributes_are_set_read_and_refused(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="news")
    news = topic_arn("news")
    named = {"TopicArn": news, "AttributeName": "DisplayName", "AttributeValue": "N"}
    await sns.ok("SetTopicAttributes", **named)
    entries = entries_of(await sns.ok("GetTopicAttributes", TopicArn=news))
    assert entries["DisplayName"] == "N"
    assert entries["TracingConfig"] == "PassThrough"
    assert entries["SubscriptionsConfirmed"] == "0"
    await sns.ok("SetTopicAttributes", TopicArn=news, AttributeName="DisplayName")
    assert entries_of(await sns.ok("GetTopicAttributes", TopicArn=news))["DisplayName"] == ""
    refused = {"TopicArn": news}
    for name, value in (
        ("MaximumMessageSize", "10"),
        ("Policy", "{}"),
        ("KmsMasterKeyId", "k"),
        ("TracingConfig", "Active"),
        ("ContentBasedDeduplication", "true"),
        ("HTTPSuccessFeedbackRoleArn", "r"),
        ("Nope", "x"),
    ):
        assert (
            await sns.code(
                "SetTopicAttributes", AttributeName=name, AttributeValue=value, **refused
            )
            == "InvalidParameter"
        )
    assert await sns.code("GetTopicAttributes", TopicArn=topic_arn("missing")) == "NotFound"


async def test_delete_topic_is_idempotent(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="gone")
    await sns.ok("DeleteTopic", TopicArn=topic_arn("gone"))
    await sns.ok("DeleteTopic", TopicArn=topic_arn("gone"))
    assert await sns.code("GetTopicAttributes", TopicArn=topic_arn("gone")) == "NotFound"


async def test_tags_are_set_listed_and_removed(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="tagged")
    resource = topic_arn("tagged")
    await sns.ok("TagResource", ResourceArn=resource, Tags=[{"Key": "env", "Value": "test"}])
    listed = await sns.ok("ListTagsForResource", ResourceArn=resource)
    assert [m.findtext("Key") for m in listed.iter("member")] == ["env"]
    await sns.ok("UntagResource", ResourceArn=resource, TagKeys=["env"])
    listed = await sns.ok("ListTagsForResource", ResourceArn=resource)
    assert list(listed.iter("member")) == []
    missing = topic_arn("nothing")
    assert await sns.code("TagResource", ResourceArn=missing, Tags=[]) == "ResourceNotFound"


async def test_tag_and_untag_answers_carry_the_empty_result_element(sns: Sns) -> None:
    # The official SNS model wraps these two answers in TagResourceResult and UntagResourceResult,
    # and the official boto3 client fails when that element is missing.
    await sns.ok("CreateTopic", Name="wrapped")
    resource = topic_arn("wrapped")
    tagged = await sns.ok("TagResource", ResourceArn=resource, Tags=[{"Key": "k", "Value": "v"}])
    assert tagged.find("TagResourceResult") is not None
    untagged = await sns.ok("UntagResource", ResourceArn=resource, TagKeys=["k"])
    assert untagged.find("UntagResourceResult") is not None


@pytest.mark.parametrize(
    "action",
    ["CreateSMSSandboxPhoneNumber", "CreatePlatformApplication", "GetDataProtectionPolicy"],
)
async def test_operations_not_served_are_refused_with_a_reason(sns: Sns, action: str) -> None:
    assert await sns.code(action) == "InvalidAction"


async def test_add_permission_is_an_access_policy_and_refused(sns: Sns) -> None:
    assert await sns.code("AddPermission") == "InvalidAction"


async def test_protocols_not_served_and_unknown_ones_are_refused(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="pro")
    topic = topic_arn("pro")
    for protocol in ("sms", "application", "lambda", "firehose", "pigeon"):
        code = await sns.code("Subscribe", TopicArn=topic, Protocol=protocol, Endpoint="x")
        assert code == "InvalidParameter"


# Subscriptions --------------------------------------------------------------------------------


async def test_an_sqs_subscription_is_active_at_once_and_can_be_removed(sns: Sns) -> None:
    await sns.aws.queue("orders")
    await sns.ok("CreateTopic", Name="orders-topic")
    topic = topic_arn("orders-topic")
    made = await sns.ok("Subscribe", TopicArn=topic, Protocol="sqs", Endpoint=arn("orders"))
    sub = made.findtext("SubscribeResult/SubscriptionArn") or ""
    assert sub.startswith(topic + ":")
    listed = await sns.ok("ListSubscriptionsByTopic", TopicArn=topic)
    member = listed.find("ListSubscriptionsByTopicResult/Subscriptions/member")
    assert member is not None
    assert member.findtext("SubscriptionArn") == sub
    assert member.findtext("Protocol") == "sqs"
    got = entries_of(await sns.ok("GetSubscriptionAttributes", SubscriptionArn=sub))
    assert got["PendingConfirmation"] == "false"
    assert got["RawMessageDelivery"] == "false"
    await sns.ok("Unsubscribe", SubscriptionArn=sub)
    listed = await sns.ok("ListSubscriptionsByTopic", TopicArn=topic)
    assert list(listed.iter("member")) == []


async def test_an_sqs_subscription_needs_a_queue_the_key_may_use(sns: Sns) -> None:
    await sns.aws.queue("orders")
    await sns.ok("CreateTopic", Name="app-orders")
    limited = sns.as_key("test-limited", "test-limited-secret")
    code = await limited.code(
        "Subscribe", TopicArn=topic_arn("app-orders"), Protocol="sqs", Endpoint=arn("orders")
    )
    assert code == "AuthorizationError"


async def test_a_dead_letter_target_must_be_a_name_the_key_may_use(sns: Sns) -> None:
    await sns.aws.queue("app-q")
    await sns.aws.queue("dlq")
    await sns.ok("CreateTopic", Name="app-flt")
    made = await sns.ok(
        "Subscribe", TopicArn=topic_arn("app-flt"), Protocol="sqs", Endpoint=arn("app-q")
    )
    sub = made.findtext("SubscribeResult/SubscriptionArn") or ""
    limited = sns.as_key("test-limited", "test-limited-secret")
    code = await limited.code(
        "SetSubscriptionAttributes",
        SubscriptionArn=sub,
        AttributeName="RedrivePolicy",
        AttributeValue='{{"deadLetterTargetArn": "{}"}}'.format(arn("dlq")),
    )
    assert code == "AuthorizationError"


async def test_subscribe_refuses_what_this_server_cannot_send_to(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="pick")
    await sns.ok("CreateTopic", Name="fifo-pick.fifo")
    await sns.aws.queue("standard-q")
    topic = topic_arn("pick")
    cases = {
        ("http", "http://93.184.216.34/h"): "InvalidParameter",
        ("https", "http://93.184.216.34/h"): "InvalidParameter",
        ("https", "https://user:pw@93.184.216.34/h"): "InvalidParameter",
        ("email", "not-an-address"): "InvalidParameter",
        ("email", "someone@example.com"): "InvalidParameter",
        ("sqs", arn("missing")): "InvalidParameter",
        ("sqs", "https://example.com/queue"): "InvalidParameter",
    }
    for (protocol, endpoint), code in cases.items():
        assert (
            await sns.code("Subscribe", TopicArn=topic, Protocol=protocol, Endpoint=endpoint)
            == code
        )
    fifo = topic_arn("fifo-pick.fifo")
    mismatch = {"TopicArn": fifo, "Protocol": "sqs", "Endpoint": arn("standard-q")}
    assert await sns.code("Subscribe", **mismatch) == "InvalidParameter"


async def test_an_https_subscription_waits_for_its_confirmation(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="news-http")
    topic = topic_arn("news-http")
    made = await sns.ok("Subscribe", TopicArn=topic, Protocol="https", Endpoint=HTTPS)
    assert made.findtext("SubscribeResult/SubscriptionArn") == "pending confirmation"
    with_arn = await sns.ok(
        "Subscribe",
        TopicArn=topic,
        Protocol="https",
        Endpoint="https://93.184.216.35/other",
        ReturnSubscriptionArn=True,
    )
    assert (with_arn.findtext("SubscribeResult/SubscriptionArn") or "").startswith(topic + ":")
    listed = await sns.ok("ListSubscriptionsByTopic", TopicArn=topic)
    arns = [m.findtext("SubscriptionArn") for m in listed.iter("member")]
    assert arns.count("PendingConfirmation") == 2
    token = await pending_token(sns, "news-http")
    assert await sns.code("ConfirmSubscription", TopicArn=topic, Token="nope") == "InvalidParameter"
    confirmed = await sns.ok("ConfirmSubscription", TopicArn=topic, Token=token)
    assert (confirmed.findtext("ConfirmSubscriptionResult/SubscriptionArn") or "").startswith(topic)


async def test_the_confirm_link_needs_no_signature_and_is_not_authenticated(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="link-news")
    topic = topic_arn("link-news")
    await sns.ok("Subscribe", TopicArn=topic, Protocol="https", Endpoint=HTTPS)
    token = await pending_token(sns, "link-news")
    query = urlencode({"Action": "ConfirmSubscription", "TopicArn": topic, "Token": token})
    response = await sns.aws.http.get(f"/?{query}")
    assert response.status_code == 200
    root = ElementTree.fromstring(response.content)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    sub = root.findtext("ConfirmSubscriptionResult/SubscriptionArn") or ""
    assert sub.startswith(topic + ":")
    got = entries_of(await sns.ok("GetSubscriptionAttributes", SubscriptionArn=sub))
    assert got["ConfirmationWasAuthenticated"] == "false"


async def test_a_link_cannot_unsubscribe_when_the_subscription_needs_a_signature(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="signed-news")
    topic = topic_arn("signed-news")
    await sns.ok("Subscribe", TopicArn=topic, Protocol="https", Endpoint=HTTPS)
    token = await pending_token(sns, "signed-news")
    confirmed = await sns.ok(
        "ConfirmSubscription", TopicArn=topic, Token=token, AuthenticateOnUnsubscribe=True
    )
    sub = confirmed.findtext("ConfirmSubscriptionResult/SubscriptionArn") or ""
    query = urlencode({"Action": "Unsubscribe", "SubscriptionArn": sub})
    response = await sns.aws.http.get(f"/?{query}")
    assert response.status_code == 403
    await sns.ok("Unsubscribe", SubscriptionArn=sub)


async def test_subscription_attributes_are_checked_when_set(sns: Sns) -> None:
    await sns.aws.queue("flt-q")
    await sns.ok("CreateTopic", Name="flt")
    made = await sns.ok(
        "Subscribe", TopicArn=topic_arn("flt"), Protocol="sqs", Endpoint=arn("flt-q")
    )
    sub = made.findtext("SubscribeResult/SubscriptionArn") or ""

    def change(name: str, value: str) -> dict[str, Any]:
        return {"SubscriptionArn": sub, "AttributeName": name, "AttributeValue": value}

    await sns.ok("SetSubscriptionAttributes", **change("FilterPolicy", '{"color": ["red"]}'))
    got = entries_of(await sns.ok("GetSubscriptionAttributes", SubscriptionArn=sub))
    assert got["FilterPolicy"] == '{"color": ["red"]}'
    for name, value in (
        ("FilterPolicy", '{"a": ["x"]'),
        ("FilterPolicy", '{"a": "x"}'),
        ("FilterPolicy", '{"a": [{"ip-address": "10.0.0.0/8"}]}'),
        ("FilterPolicyScope", "Nope"),
        ("RawMessageDelivery", "maybe"),
        ("DeliveryPolicy", "{}"),
        ("ReplayStatus", "Completed"),
        ("SubscriptionRoleArn", "r"),
        ("RedrivePolicy", '{{"deadLetterTargetArn": "{}"}}'.format(arn("no-such-dlq"))),
        ("Nope", "x"),
    ):
        code = await sns.code("SetSubscriptionAttributes", **change(name, value))
        assert code == "InvalidParameter"
    await sns.ok("SetSubscriptionAttributes", **change("FilterPolicy", ""))
    assert "FilterPolicy" not in entries_of(
        await sns.ok("GetSubscriptionAttributes", SubscriptionArn=sub)
    )


async def test_list_subscriptions_shows_pending_and_active(sns: Sns) -> None:
    await sns.aws.queue("all-q")
    await sns.ok("CreateTopic", Name="all-topic")
    topic = topic_arn("all-topic")
    await sns.ok("Subscribe", TopicArn=topic, Protocol="https", Endpoint=HTTPS)
    await sns.ok("Subscribe", TopicArn=topic, Protocol="sqs", Endpoint=arn("all-q"))
    root = await sns.ok("ListSubscriptions")
    states = [m.findtext("SubscriptionArn") for m in root.iter("member")]
    assert "PendingConfirmation" in states
    assert sum(1 for state in states if state and state.startswith(topic + ":")) == 1
    assert await sns.code("ListSubscriptionsByTopic", TopicArn=topic_arn("none")) == "NotFound"
    bad_token = {"TopicArn": topic, "NextToken": "x"}
    assert await sns.code("ListSubscriptionsByTopic", **bad_token) == "InvalidParameter"


async def test_an_unsubscribe_of_a_missing_subscription_is_not_found(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="none-sub")
    missing = topic_arn("none-sub") + ":99999"
    assert await sns.code("Unsubscribe", SubscriptionArn=missing) == "NotFound"
    assert await sns.code("Unsubscribe", SubscriptionArn="arn:aws:sns:eu:1:x:y") == "NotFound"
