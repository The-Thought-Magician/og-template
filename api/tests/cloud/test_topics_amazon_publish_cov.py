"""Amazon SNS publishing through the server's routes: the message and its attributes, the
deduplication of a FIFO topic, and what each kind of subscriber is sent. Each test names what must
hold. No call reaches a real cloud; a subscriber's copy is read from the queued pushes."""

import json
import logging
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text

from app.cloud.topics import amazon_publish
from app.models import CloudPush

from .conftest import arn
from .test_topics_amazon import HTTPS, Sns, pending_token, sns  # noqa: F401
from .test_topics_amazon_topics_cov import make_topic, raw_call, topic_arn


async def queued(sns: Sns) -> list[CloudPush]:
    async with sns.sessions() as session:
        return list(await session.scalars(select(CloudPush).order_by(CloudPush.id)))


async def published(sns: Sns, before: int) -> list[CloudPush]:
    """The pushes queued after the first `before` ones: a confirmation is also a push."""
    return (await queued(sns))[before:]


async def confirm_first(sns: Sns, topic: str) -> None:
    token = await pending_token(sns, topic)
    await sns.ok("ConfirmSubscription", TopicArn=topic_arn(topic), Token=token)


async def test_a_json_message_needs_text_for_every_protocol(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code(
        "Publish",
        TopicArn=topic_arn("orders"),
        Message='{"default": "x", "sqs": 1}',
        MessageStructure="json",
    )
    assert code == "InvalidParameter"


async def test_a_message_group_id_must_be_made_of_allowed_characters(sns: Sns) -> None:
    await sns.ok("CreateTopic", Name="orders.fifo")
    code = await sns.code(
        "Publish", TopicArn=topic_arn("orders.fifo"), Message="m", MessageGroupId="bad group"
    )
    assert code == "InvalidParameter"


async def test_a_message_attribute_needs_a_value(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code(
        "Publish",
        TopicArn=topic_arn("orders"),
        Message="m",
        MessageAttributes={"color": {"DataType": "String", "StringValue": ""}},
    )
    assert code == "InvalidParameter"


async def test_a_string_array_attribute_is_checked_as_a_list(sns: Sns) -> None:
    await make_topic(sns, "orders")
    ok = await sns.call(
        "Publish",
        TopicArn=topic_arn("orders"),
        Message="m",
        MessageAttributes={"ids": {"DataType": "String.Array", "StringValue": '["a", "b"]'}},
    )
    assert ok[0] == 200
    bad = await sns.code(
        "Publish",
        TopicArn=topic_arn("orders"),
        Message="m",
        MessageAttributes={"ids": {"DataType": "String.Array", "StringValue": "{}"}},
    )
    assert bad == "InvalidParameter"


async def test_a_content_based_fifo_topic_makes_its_own_deduplication_id(sns: Sns) -> None:
    await sns.ok(
        "CreateTopic",
        Name="orders.fifo",
        Attributes={"ContentBasedDeduplication": "true"},
    )
    await sns.ok("Publish", TopicArn=topic_arn("orders.fifo"), Message="m", MessageGroupId="g")
    await sns.ok("CreateTopic", Name="other.fifo")
    missing = await sns.code(
        "Publish", TopicArn=topic_arn("other.fifo"), Message="m", MessageGroupId="g"
    )
    assert missing == "InvalidParameter"


async def test_an_email_subscriber_gets_a_mail_when_mail_is_on(
    sns: Sns, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sns.settings, "cloud_topic_email", True)
    await make_topic(sns, "orders")
    await sns.ok(
        "Subscribe", TopicArn=topic_arn("orders"), Protocol="email", Endpoint="ops@example.test"
    )
    await confirm_first(sns, "orders")
    before = len(await queued(sns))
    await sns.ok("Publish", TopicArn=topic_arn("orders"), Message="hello", Subject="Hi")
    [mail] = await published(sns, before)
    assert mail.request["email"] == "ops@example.test"
    assert mail.request["subject"] == "Hi"


async def test_an_email_json_subscriber_gets_the_message_in_an_envelope(
    sns: Sns, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sns.settings, "cloud_topic_email", True)
    await make_topic(sns, "orders")
    await sns.ok(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="email-json",
        Endpoint="ops@example.test",
    )
    await confirm_first(sns, "orders")
    before = len(await queued(sns))
    await sns.ok("Publish", TopicArn=topic_arn("orders"), Message="hello")
    [mail] = await published(sns, before)
    assert mail.request["email"] == "ops@example.test"
    assert json.loads(mail.body)["Message"] == "hello"


async def test_a_raw_delivery_sends_the_message_text_alone(sns: Sns) -> None:
    await make_topic(sns, "orders")
    await sns.ok(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="https",
        Endpoint=HTTPS,
        Attributes={"RawMessageDelivery": "true"},
    )
    await confirm_first(sns, "orders")
    before = len(await queued(sns))
    await sns.ok("Publish", TopicArn=topic_arn("orders"), Message="plain")
    [push] = await published(sns, before)
    assert push.body == b"plain"


async def test_a_subscriber_whose_address_is_refused_is_skipped(
    sns: Sns, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sns.settings, "cloud_push_local", True)
    await make_topic(sns, "orders")
    await sns.ok(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="http",
        Endpoint="http://93.184.216.34/a",
    )
    await confirm_first(sns, "orders")
    monkeypatch.setattr(sns.settings, "cloud_push_local", False)
    await sns.ok("Subscribe", TopicArn=topic_arn("orders"), Protocol="https", Endpoint=HTTPS)
    await confirm_first(sns, "orders")
    before = len(await queued(sns))
    await sns.ok("Publish", TopicArn=topic_arn("orders"), Message="m")
    pushes = await published(sns, before)
    assert [push.request["url"] for push in pushes] == [HTTPS]


async def test_a_publish_batch_entry_that_is_not_a_map_is_refused(sns: Sns) -> None:
    await make_topic(sns, "orders")
    status, root = await raw_call(
        sns,
        "Action=PublishBatch&Version=2010-03-31"
        f"&TopicArn={topic_arn('orders')}&PublishBatchRequestEntries.member.1=x",
    )
    assert status == 400
    assert root.findtext("Error/Code") == "InvalidParameter"


async def test_a_queue_subscriber_that_was_deleted_is_skipped_and_the_publish_succeeds(
    sns: Sns,
) -> None:
    url = await sns.aws.queue("gone-queue")
    await make_topic(sns, "orders")
    await sns.ok(
        "Subscribe", TopicArn=topic_arn("orders"), Protocol="sqs", Endpoint=arn("gone-queue")
    )
    await sns.aws.sqs("DeleteQueue", QueueUrl=url)
    await sns.ok("Publish", TopicArn=topic_arn("orders"), Message="m")


async def test_a_dead_letter_too_big_for_its_queue_is_logged_and_not_kept(
    sns: Sns, caplog: pytest.LogCaptureFixture
) -> None:
    await sns.aws.queue("small-dlq", MaximumMessageSize="1024")
    caplog.set_level(logging.INFO)
    now = datetime.now(UTC)
    async with sns.sessions.begin() as session:
        row = CloudPush(
            cloud="amazon",
            request={"dead_letter": "small-dlq"},
            body=b"x" * 2000,
            settings={},
            next_at=now,
            first_at=now,
        )
        session.add(row)
        await session.flush()
        await amazon_publish.dead_letter(session, row, now)
    async with sns.sessions() as session:
        count = await session.scalar(text("SELECT count(*) FROM cloud_messages"))
    assert count == 0
    assert "could not be put in its dead letter queue" in caplog.text
