"""Amazon SNS publishing: the envelope and its signature, raw delivery, filters, batches, and the
pushes to https subscribers with their confirmation, retries and dead letters. The pushes go to a
fake transport, and the test sends each one with the sender's own step."""

import base64
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import text

from app.cloud.call import Refused
from app.cloud.topics import amazon_policy, amazon_publish, push
from app.models import CloudPush

from .conftest import arn
from .test_topics_amazon import HTTPS, Sns, sns, topic_arn  # noqa: F401 (the fixture)

RETRY = '{"healthyRetryPolicy": {"numRetries": 2, "minDelayTarget": 1, "maxDelayTarget": 1}}'


@pytest.fixture
def pushes(sns: Sns, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    """Every push the sender makes is recorded here; `statuses` are the answers, in order."""
    state: dict[str, Any] = {"seen": [], "statuses": []}

    def handler(request: httpx.Request) -> httpx.Response:
        state["seen"].append(request)
        status = state["statuses"].pop(0) if state["statuses"] else 200
        return httpx.Response(status)

    real = httpx.AsyncClient

    def factory(**kwargs: Any) -> httpx.AsyncClient:
        return real(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(push.httpx, "AsyncClient", factory)
    yield state


def when(minutes: int) -> datetime:
    return datetime.now(UTC) + timedelta(minutes=minutes)


def verify(certificate_pem: str, note: dict[str, Any]) -> None:
    """Raises when the envelope's signature is not the one the served certificate makes."""
    key = x509.load_pem_x509_certificate(certificate_pem.encode()).public_key()
    assert isinstance(key, rsa.RSAPublicKey)
    fields = {
        "Message": note["Message"],
        "MessageId": note["MessageId"],
        "Timestamp": note["Timestamp"],
        "TopicArn": note["TopicArn"],
        "Type": note["Type"],
    }
    if "Subject" in note:
        fields["Subject"] = note["Subject"]
    data = "".join(f"{name}\n{fields[name]}\n" for name in sorted(fields)).encode()
    key.verify(base64.b64decode(note["Signature"]), data, padding.PKCS1v15(), hashes.SHA256())


# The envelope and raw delivery ------------------------------------------------------------------


async def test_a_publish_reaches_an_sqs_subscriber_as_a_signed_envelope(sns: Sns) -> None:
    url = await sns.aws.queue("pub-q")
    await sns.ok("CreateTopic", Name="pub")
    topic = topic_arn("pub")
    await sns.ok("Subscribe", TopicArn=topic, Protocol="sqs", Endpoint=arn("pub-q"))
    kind = {"kind": {"DataType": "String", "StringValue": "order"}}
    sent = await sns.ok(
        "Publish", TopicArn=topic, Message="hello", Subject="hi", MessageAttributes=kind
    )
    message_id = sent.findtext("PublishResult/MessageId")
    [body] = await sns.aws.bodies(url)
    note = json.loads(body)
    assert note["Type"] == "Notification"
    assert note["MessageId"] == message_id
    assert note["Message"] == "hello" and note["Subject"] == "hi"
    assert note["SignatureVersion"] == "2"
    assert note["MessageAttributes"] == {"kind": {"Type": "String", "Value": "order"}}
    assert "Action=Unsubscribe" in note["UnsubscribeURL"]
    certificate = await sns.aws.http.get("/sns/certificate.pem")
    verify(certificate.text, note)


async def test_a_changed_envelope_does_not_verify(sns: Sns) -> None:
    url = await sns.aws.queue("tamper-q")
    await sns.ok("CreateTopic", Name="tamper")
    topic = topic_arn("tamper")
    await sns.ok("Subscribe", TopicArn=topic, Protocol="sqs", Endpoint=arn("tamper-q"))
    await sns.ok("Publish", TopicArn=topic, Message="real")
    [body] = await sns.aws.bodies(url)
    note = json.loads(body)
    note["Message"] = "forged"
    certificate = await sns.aws.http.get("/sns/certificate.pem")
    with pytest.raises(InvalidSignature):
        verify(certificate.text, note)


async def test_raw_delivery_sends_the_text_alone(sns: Sns) -> None:
    url = await sns.aws.queue("raw-q")
    await sns.ok("CreateTopic", Name="raw")
    topic = topic_arn("raw")
    await sns.ok(
        "Subscribe",
        TopicArn=topic,
        Protocol="sqs",
        Endpoint=arn("raw-q"),
        Attributes={"RawMessageDelivery": "true"},
    )
    await sns.ok("Publish", TopicArn=topic, Message="plain text")
    assert await sns.aws.bodies(url) == ["plain text"]


async def test_message_structure_json_gives_each_protocol_its_own_text(sns: Sns) -> None:
    url = await sns.aws.queue("structure-q")
    await sns.ok("CreateTopic", Name="structure")
    topic = topic_arn("structure")
    await sns.ok(
        "Subscribe",
        TopicArn=topic,
        Protocol="sqs",
        Endpoint=arn("structure-q"),
        Attributes={"RawMessageDelivery": "true"},
    )
    message = json.dumps({"default": "d", "sqs": "for the queue"})
    await sns.ok("Publish", TopicArn=topic, Message=message, MessageStructure="json")
    assert await sns.aws.bodies(url) == ["for the queue"]


async def test_filters_decide_who_gets_each_message(sns: Sns) -> None:
    attrs_url = await sns.aws.queue("attrs-q")
    body_url = await sns.aws.queue("body-q")
    await sns.ok("CreateTopic", Name="filtered")
    topic = topic_arn("filtered")
    raw = {"RawMessageDelivery": "true"}
    by_attribute = {**raw, "FilterPolicy": '{"color": ["red"]}'}
    by_body = {**raw, "FilterPolicyScope": "MessageBody", "FilterPolicy": '{"kind": ["order"]}'}
    await sns.ok(
        "Subscribe",
        TopicArn=topic,
        Protocol="sqs",
        Endpoint=arn("attrs-q"),
        Attributes=by_attribute,
    )
    await sns.ok(
        "Subscribe", TopicArn=topic, Protocol="sqs", Endpoint=arn("body-q"), Attributes=by_body
    )
    red = {"color": {"DataType": "String", "StringValue": "red"}}
    blue = {"color": {"DataType": "String", "StringValue": "blue"}}
    await sns.ok("Publish", TopicArn=topic, Message='{"kind": "order"}', MessageAttributes=red)
    await sns.ok("Publish", TopicArn=topic, Message='{"kind": "refund"}', MessageAttributes=blue)
    await sns.ok("Publish", TopicArn=topic, Message="plain", MessageAttributes=red)
    assert await sns.aws.bodies(attrs_url) == ['{"kind": "order"}', "plain"]
    assert await sns.aws.bodies(body_url) == ['{"kind": "order"}']


@pytest.mark.parametrize(
    ("policy", "node", "expected"),
    [
        ({"color": ["red", "blue"]}, {"color": "blue"}, True),
        ({"color": ["red"]}, {"color": "blue"}, False),
        ({"color": ["red"]}, {}, False),
        ({"color": [{"anything-but": "red"}]}, {"color": "blue"}, True),
        ({"color": [{"anything-but": ["red", "blue"]}]}, {"color": "blue"}, False),
        ({"color": [{"anything-but": "red"}]}, {}, False),
        ({"color": [{"prefix": "re"}]}, {"color": "red"}, True),
        ({"color": [{"suffix": "ed"}]}, {"color": "red"}, True),
        ({"color": [{"equals-ignore-case": "RED"}]}, {"color": "red"}, True),
        ({"size": [{"numeric": [">", 0, "<=", 10]}]}, {"size": "7"}, True),
        ({"size": [{"numeric": [">", 0, "<=", 10]}]}, {"size": "70"}, False),
        ({"size": [{"numeric": ["=", 3]}]}, {"size": 3}, True),
        ({"size": [{"numeric": ["=", 3]}]}, {"size": "x"}, False),
        ({"color": [{"exists": True}]}, {"color": ""}, True),
        ({"color": [{"exists": False}]}, {}, True),
        ({"color": [{"exists": False}]}, {"color": "x"}, False),
        ({"tags": ["a"]}, {"tags": ["a", "b"]}, True),
        ({"tags": ["c"]}, {"tags": ["a", "b"]}, False),
        ({"$or": [{"a": ["1"]}, {"b": ["2"]}]}, {"b": "2"}, True),
        ({"$or": [{"a": ["1"]}, {"b": ["2"]}]}, {"b": "3"}, False),
        ({"order": {"id": ["7"]}}, {"order": {"id": "7"}}, True),
        ({"order": {"id": ["7"]}}, {"order": [{"id": "7"}]}, True),
        ({"order": {"id": ["7"]}}, {"order": "x"}, False),
    ],
)
def test_filter_matchers(policy: dict[str, Any], node: dict[str, Any], expected: bool) -> None:
    assert amazon_policy.matches(policy, node) is expected


@pytest.mark.parametrize(
    "policy",
    [
        "[]",
        '{"a": []}',
        '{"a": "x"}',
        '{"a": [{"prefix": 1}]}',
        '{"a": [{"numeric": [">"]}]}',
        '{"a": [{"numeric": ["~", 1]}]}',
        '{"a": [{"exists": "yes"}]}',
        '{"a": [{"unknown": 1}]}',
        '{"a": [{"ip-address": "10.0.0.0/8"}]}',
        '{"$or": []}',
        '{"$or": [1]}',
        '{"a": [null]}',
        '{"a": [{"x": 1, "y": 2}]}',
    ],
)
def test_bad_filter_policies_are_refused(policy: str) -> None:
    with pytest.raises(Refused):
        amazon_policy.filter_policy(policy)


def test_a_string_array_attribute_is_matched_by_its_items() -> None:
    array = {"tags": {"DataType": "String.Array", "StringValue": '["a", "b"]'}}
    assert amazon_policy.attribute_node(array) == {"tags": ["a", "b"]}
    text_node = {"x": {"DataType": "String", "StringValue": "[1"}}
    assert amazon_policy.attribute_node(text_node) == {"x": "[1"}


# Delivery policies ----------------------------------------------------------------------------


def test_the_default_delivery_policy_is_three_retries_twenty_seconds_apart() -> None:
    retry = amazon_policy.retry_of(None)
    assert (retry.attempts, retry.first, retry.largest) == (4, 20.0, 20.0)
    assert retry.delay(1) == 20.0


def test_a_delivery_policy_sets_the_push_rule() -> None:
    policy = (
        '{"healthyRetryPolicy": {"numNoDelayRetries": 2, "numRetries": 4, "minDelayTarget": 5,'
        ' "maxDelayTarget": 60, "backoffFunction": "exponential"},'
        ' "requestPolicy": {"headerContentType": "application/json"}}'
    )
    retry = amazon_policy.retry_of(policy)
    assert (retry.attempts, retry.immediate) == (5, 2)
    assert [retry.delay(n) for n in range(1, 5)] == [0.0, 0.0, 5.0, 10.0]
    assert amazon_policy.content_type(policy) == "application/json"
    assert amazon_policy.content_type(None) == amazon_policy.DEFAULT_TYPE


@pytest.mark.parametrize(
    "policy",
    [
        '{"throttlePolicy": {"maxReceivesPerSecond": 1}}',
        '{"healthyRetryPolicy": {"numRetries": 101}}',
        '{"healthyRetryPolicy": {"minDelayTarget": 9, "maxDelayTarget": 2}}',
        '{"healthyRetryPolicy": {"numRetries": 1, "numNoDelayRetries": 2}}',
        '{"healthyRetryPolicy": {"backoffFunction": "random"}}',
        '{"healthyRetryPolicy": {"unknown": 1}}',
        '{"requestPolicy": {"headerContentType": ""}}',
        '{"requestPolicy": {"other": "x"}}',
        '{"unknown": {}}',
        '{"healthyRetryPolicy": 3}',
    ],
)
def test_bad_delivery_policies_are_refused(policy: str) -> None:
    with pytest.raises(Refused):
        amazon_policy.delivery_policy(policy)


# Publishing and its refusals ------------------------------------------------------------------


async def test_publish_refusals_are_plain_and_specific(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="rules")
    topic = topic_arn("rules")

    async def refused(**params: Any) -> str:
        return await sns.code("Publish", TopicArn=topic, **params)

    assert await sns.code("Publish", PhoneNumber="+15550100", Message="x") == "InvalidParameter"
    assert await sns.code("Publish", TargetArn="arn:x", Message="x") == "InvalidParameter"
    assert await refused(Message="x", MessageStructure="xml") == "InvalidParameter"
    assert await refused(Message="{}", MessageStructure="json") == "InvalidParameter"
    assert await refused(Message="x", Subject="y" * 101) == "InvalidParameter"
    assert await refused(Message="x", Subject="a\nb") == "InvalidParameter"
    bad_name = {"AWS.x": {"DataType": "String", "StringValue": "1"}}
    assert await refused(Message="x", MessageAttributes=bad_name) == "InvalidParameter"
    blob = {"a": {"DataType": "Blob", "StringValue": "1"}}
    assert await refused(Message="x", MessageAttributes=blob) == "InvalidParameter"
    bytes_ = {"a": {"DataType": "Binary", "BinaryValue": "%%%"}}
    assert await refused(Message="x", MessageAttributes=bytes_) == "InvalidParameter"
    number = {"a": {"DataType": "Number", "StringValue": "abc"}}
    assert await refused(Message="x", MessageAttributes=number) == "InvalidParameter"
    listing = {"a": {"DataType": "String.Array", "StringValue": "x"}}
    assert await refused(Message="x", MessageAttributes=listing) == "InvalidParameter"
    many = {f"a{index}": {"DataType": "String", "StringValue": "1"} for index in range(11)}
    assert await refused(Message="x", MessageAttributes=many) == "InvalidParameter"
    assert await refused(Message="x" * 262145) == "InvalidParameter"
    assert await refused(Message="x", MessageDeduplicationId="d") == "InvalidParameter"
    assert await refused(Message="") == "InvalidParameter"
    missing = topic_arn("no-such")
    assert await sns.code("Publish", TopicArn=missing, Message="x") == "NotFound"


async def test_a_fifo_topic_needs_a_group_and_an_id_unless_content_based(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="ordered.fifo")
    topic = topic_arn("ordered.fifo")
    assert await sns.code("Publish", TopicArn=topic, Message="x") == "InvalidParameter"
    no_id = {"TopicArn": topic, "Message": "x", "MessageGroupId": "g"}
    assert await sns.code("Publish", **no_id) == "InvalidParameter"
    sent = await sns.ok(
        "Publish", TopicArn=topic, Message="x", MessageGroupId="g", MessageDeduplicationId="d"
    )
    assert sent.findtext("PublishResult/SequenceNumber") == "0"


async def test_a_fifo_topic_drops_a_repeat_and_content_based_dedup_works(sns: Sns) -> None:
    url = await sns.aws.queue("ordered-q.fifo")
    await sns.ok("CreateTopic", Name="ordered2.fifo")
    topic = topic_arn("ordered2.fifo")
    await sns.ok("Subscribe", TopicArn=topic, Protocol="sqs", Endpoint=arn("ordered-q.fifo"))
    for _ in range(2):
        await sns.ok(
            "Publish",
            TopicArn=topic,
            Message="one",
            MessageGroupId="g",
            MessageDeduplicationId="d1",
        )
    assert len(await sns.aws.bodies(url)) == 1


async def test_a_batch_publishes_what_it_can_and_reports_the_rest(sns: Sns) -> None:
    url = await sns.aws.queue("batch-q")
    await sns.ok("CreateTopic", Name="batch")
    topic = topic_arn("batch")
    await sns.ok(
        "Subscribe",
        TopicArn=topic,
        Protocol="sqs",
        Endpoint=arn("batch-q"),
        Attributes={"RawMessageDelivery": "true"},
    )
    entries = [{"Id": "ok", "Message": "fine"}, {"Id": "bad", "Message": ""}]
    root = await sns.ok("PublishBatch", TopicArn=topic, PublishBatchRequestEntries=entries)
    assert root.findtext("PublishBatchResult/Successful/member/Id") == "ok"
    failed = root.find("PublishBatchResult/Failed/member")
    assert failed is not None
    assert failed.findtext("Id") == "bad"
    assert failed.findtext("SenderFault") == "true"
    assert await sns.aws.bodies(url) == ["fine"]


async def test_batch_limits_are_refused_as_a_whole(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="limits")
    topic = topic_arn("limits")
    assert await sns.code("PublishBatch", TopicArn=topic) == "EmptyBatchRequest"
    many = [{"Id": f"e{index}", "Message": "x"} for index in range(11)]
    code = await sns.code("PublishBatch", TopicArn=topic, PublishBatchRequestEntries=many)
    assert code == "TooManyEntriesInBatchRequest"
    same = [{"Id": "a", "Message": "x"}, {"Id": "a", "Message": "y"}]
    code = await sns.code("PublishBatch", TopicArn=topic, PublishBatchRequestEntries=same)
    assert code == "BatchEntryIdsNotDistinct"
    bad = [{"Id": "a b", "Message": "x"}]
    assert await sns.code("PublishBatch", TopicArn=topic, PublishBatchRequestEntries=bad) == (
        "InvalidBatchEntryId"
    )
    large = [{"Id": "a", "Message": "x" * 200000}, {"Id": "b", "Message": "y" * 200000}]
    code = await sns.code("PublishBatch", TopicArn=topic, PublishBatchRequestEntries=large)
    assert code == "BatchRequestTooLong"


# Pushes to https subscribers ------------------------------------------------------------------


async def test_an_https_subscriber_is_confirmed_then_gets_signed_pushes_with_retries(
    sns: Sns, pushes: dict[str, Any]
) -> None:
    dlq_url = await sns.aws.queue("dlq")
    await sns.ok("CreateTopic", Name="hook")
    topic = topic_arn("hook")
    dead = json.dumps({"deadLetterTargetArn": arn("dlq")})
    attributes = {"DeliveryPolicy": RETRY, "RedrivePolicy": dead}
    await sns.ok(
        "Subscribe", TopicArn=topic, Protocol="https", Endpoint=HTTPS, Attributes=attributes
    )
    await sns.ok("Publish", TopicArn=topic, Message="early")
    await push.tick(sns.sessions, sns.settings, when(1))
    [confirm] = pushes["seen"]
    assert confirm.headers["x-amz-sns-message-type"] == "SubscriptionConfirmation"
    assert json.loads(confirm.content)["Message"].startswith("You have chosen")
    token = json.loads(confirm.content)["Token"]
    await sns.ok("ConfirmSubscription", TopicArn=topic, Token=token)
    await sns.ok("Publish", TopicArn=topic, Message="news")
    pushes["statuses"] = [500, 200]
    await push.tick(sns.sessions, sns.settings, when(2))
    await push.tick(sns.sessions, sns.settings, when(3))
    notices = [
        r for r in pushes["seen"] if r.headers.get("x-amz-sns-message-type") == "Notification"
    ]
    assert len(notices) == 2
    assert json.loads(notices[-1].content)["Message"] == "news"
    assert notices[-1].headers["user-agent"] == "Amazon Simple Notification Service Agent"
    pushes["statuses"] = [404]
    await sns.ok("Publish", TopicArn=topic, Message="lost")
    # The letter is made at this moment and is read at the real time, so the tick uses it too.
    await push.tick(sns.sessions, sns.settings, datetime.now(UTC))
    [letter] = await sns.aws.bodies(dlq_url)
    assert json.loads(letter)["Message"] == "lost"


async def test_a_push_to_a_private_address_is_never_sent(sns: Sns, pushes: dict[str, Any]) -> None:
    await sns.ok("CreateTopic", Name="private")
    topic = topic_arn("private")
    await sns.ok("Subscribe", TopicArn=topic, Protocol="https", Endpoint="https://10.0.0.1/x")
    await push.tick(sns.sessions, sns.settings, when(1))
    assert pushes["seen"] == []


async def test_a_dead_letter_is_skipped_when_its_queue_is_missing_or_fifo(sns: Sns) -> None:
    await sns.aws.queue("fifo-dlq.fifo")
    async with sns.sessions.begin() as session:
        row = CloudPush(
            cloud="amazon",
            request={"dead_letter": "nothing-here"},
            body=b"lost",
            settings={},
            next_at=when(0),
            first_at=when(0),
        )
        session.add(row)
        await session.flush()
        await amazon_publish.dead_letter(session, row, when(0))
        row.request = {"dead_letter": "fifo-dlq.fifo"}
        await amazon_publish.dead_letter(session, row, when(0))
        row.request = {}
        await amazon_publish.dead_letter(session, row, when(0))
    async with sns.sessions() as session:
        count = await session.scalar(text("SELECT count(*) FROM cloud_messages"))
    assert count == 0
