"""Amazon SNS topics and subscriptions, reached through the server's own routes: the values that are
checked before they are stored, the tags, the pages, and the confirmations that expire. Each test
names what must hold. No call reaches a real cloud.
"""

from datetime import UTC, datetime, timedelta
from xml.etree import ElementTree

import pytest
from sqlalchemy import select

from app.cloud.topics import amazon_subs
from app.models import CloudSubscription

from .test_topics_amazon import HTTPS, Sns, entries_of, pending_token, sns, topic_arn  # noqa: F401


def attributes_of(root: ElementTree.Element) -> dict[str, str]:
    return entries_of(root)


async def raw_call(sns: Sns, form: str) -> tuple[int, ElementTree.Element]:
    """A signed SNS call with the form sent as given, for the shapes the helper cannot write."""
    headers = {"content-type": "application/x-www-form-urlencoded; charset=utf-8"}
    response = await sns.aws.send("POST", "/", form.encode(), headers, "sns")
    root = ElementTree.fromstring(response.content)
    for node in root.iter():
        node.tag = node.tag.split("}")[-1]
    return response.status_code, root


async def make_topic(sns: Sns, name: str, **params: object) -> None:
    await sns.ok("CreateTopic", Name=name, **params)


# Amazon common helpers --------------------------------------------------------------------------


async def test_a_name_given_as_a_map_is_refused_as_not_text(sns: Sns) -> None:
    code = await sns.code("CreateTopic", **{"Name.x": "1"})
    assert code == "InvalidParameter"


async def test_a_flag_other_than_true_or_false_is_refused(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="https",
        Endpoint=HTTPS,
        ReturnSubscriptionArn="yes",
    )
    assert code == "InvalidParameter"


async def test_attributes_given_as_a_list_or_tags_given_as_a_map_are_refused(sns: Sns) -> None:
    assert await sns.code("CreateTopic", Name="orders", Attributes=["x"]) == "InvalidParameter"
    assert await sns.code("CreateTopic", Name="orders", Tags={"k": "v"}) == "InvalidParameter"


async def test_a_next_token_that_is_not_a_number_is_refused(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code("ListSubscriptions", NextToken="abc")
    assert code == "InvalidParameter"


async def test_a_topic_arn_with_a_name_outside_the_rules_is_not_found(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code("GetTopicAttributes", TopicArn=topic_arn("bad*name"))
    assert code == "NotFound"


async def test_a_subscription_arn_without_an_id_is_not_found(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code("GetSubscriptionAttributes", SubscriptionArn=topic_arn("orders"))
    assert code == "NotFound"


async def test_a_subscription_of_a_topic_that_does_not_exist_is_not_found(sns: Sns) -> None:
    code = await sns.code("GetSubscriptionAttributes", SubscriptionArn=topic_arn("gone") + ":9")
    assert code == "NotFound"


# Topic attributes -------------------------------------------------------------------------------


async def test_a_display_name_over_100_characters_is_refused(sns: Sns) -> None:
    code = await sns.code("CreateTopic", Name="orders", Attributes={"DisplayName": "d" * 101})
    assert code == "InvalidParameter"


async def test_the_values_of_a_standard_topic_are_stored_as_sent(sns: Sns) -> None:
    await sns.ok(
        "CreateTopic",
        Name="orders",
        Attributes={"MaximumMessageSize": "2048", "TracingConfig": "PassThrough"},
    )
    root = await sns.ok("GetTopicAttributes", TopicArn=topic_arn("orders"))
    shown = attributes_of(root)
    assert shown["MaximumMessageSize"] == "2048"
    assert shown["TracingConfig"] == "PassThrough"


async def test_the_fifo_values_are_checked_and_shown_on_a_fifo_topic(sns: Sns) -> None:
    refused = await sns.code(
        "CreateTopic",
        Name="orders.fifo",
        Attributes={"ContentBasedDeduplication": "maybe"},
    )
    assert refused == "InvalidParameter"
    bad_scope = await sns.code(
        "CreateTopic",
        Name="orders.fifo",
        Attributes={"FifoThroughputScope": "Queue"},
    )
    assert bad_scope == "InvalidParameter"
    await sns.ok(
        "CreateTopic",
        Name="orders.fifo",
        Attributes={"ContentBasedDeduplication": "true", "FifoThroughputScope": "MessageGroup"},
    )
    shown = attributes_of(await sns.ok("GetTopicAttributes", TopicArn=topic_arn("orders.fifo")))
    assert shown["FifoTopic"] == "true"
    assert shown["ContentBasedDeduplication"] == "true"
    assert shown["FifoThroughputScope"] == "MessageGroup"


async def test_an_attribute_value_that_is_a_map_is_refused(sns: Sns) -> None:
    body = (
        "Action=CreateTopic&Version=2010-03-31&Name=orders"
        "&Attributes.entry.1.key=DisplayName&Attributes.entry.1.value.x=1"
    )
    status, root = await raw_call(sns, body)
    assert status == 400
    assert root.findtext("Error/Code") == "InvalidParameter"


async def test_a_data_protection_policy_is_refused_with_the_reason(sns: Sns) -> None:
    code = await sns.code("CreateTopic", Name="orders", DataProtectionPolicy="{}")
    assert code == "InvalidParameter"


# Tags -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "tags",
    [
        ["text"],
        [{"Value": "v"}],
        [{"Key": "k"}],
        [{"Key": "", "Value": "v"}],
    ],
)
async def test_a_tag_needs_a_key_and_a_value_within_the_limits(
    sns: Sns, tags: list[object]
) -> None:
    code = await sns.code("CreateTopic", Name="orders", Tags=tags)
    assert code == "InvalidParameter"


async def test_a_resource_arn_over_the_length_limit_is_invalid(sns: Sns) -> None:
    arn = topic_arn("orders") + "x" * 1000
    code = await sns.code("TagResource", ResourceArn=arn, Tags=[{"Key": "k", "Value": "v"}])
    assert code == "InvalidParameter"


async def test_a_key_outside_its_prefix_cannot_tag_a_topic(sns: Sns) -> None:
    await make_topic(sns, "orders")
    limited = sns.as_key("test-limited", "test-limited-secret")
    code = await limited.code(
        "TagResource", ResourceArn=topic_arn("orders"), Tags=[{"Key": "k", "Value": "v"}]
    )
    assert code == "AuthorizationError"


async def test_untag_keys_must_be_text(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code("UntagResource", ResourceArn=topic_arn("orders"), TagKeys=[{"Key": "k"}])
    assert code == "InvalidParameter"


async def test_a_tag_call_on_a_missing_topic_is_resource_not_found(sns: Sns) -> None:
    code = await sns.code(
        "TagResource", ResourceArn=topic_arn("gone"), Tags=[{"Key": "k", "Value": "v"}]
    )
    assert code == "ResourceNotFound"


# Subscriptions ----------------------------------------------------------------------------------


async def test_a_subscription_attribute_value_that_is_a_map_is_refused(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="https",
        Endpoint=HTTPS,
        Attributes={"FilterPolicy": {"x": "1"}},
    )
    assert code == "InvalidParameter"


async def test_an_empty_subscription_attribute_takes_no_setting(sns: Sns) -> None:
    await make_topic(sns, "orders")
    made = await sns.ok(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="https",
        Endpoint=HTTPS,
        Attributes={"FilterPolicy": ""},
    )
    assert made.findtext(".//SubscriptionArn")


async def test_subscribing_again_to_the_same_endpoint_gives_the_same_arn(sns: Sns) -> None:
    await make_topic(sns, "orders")
    first = await sns.ok(
        "Subscribe", TopicArn=topic_arn("orders"), Protocol="https", Endpoint=HTTPS
    )
    again = await sns.ok(
        "Subscribe", TopicArn=topic_arn("orders"), Protocol="https", Endpoint=HTTPS
    )
    assert first.findtext(".//SubscriptionArn") == again.findtext(".//SubscriptionArn")


async def test_a_protocol_and_its_address_must_agree(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="https",
        Endpoint="http://93.184.216.34/hook",
    )
    assert code == "InvalidParameter"


async def test_raw_delivery_is_refused_for_a_protocol_that_has_none(sns: Sns) -> None:
    await make_topic(sns, "orders")
    code = await sns.code(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="email",
        Endpoint="ops@example.test",
        Attributes={"RawMessageDelivery": "true"},
    )
    assert code == "InvalidParameter"


async def test_a_dead_letter_target_must_be_a_queue_of_this_server(sns: Sns) -> None:
    await make_topic(sns, "orders")
    other_region = await sns.code(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="https",
        Endpoint=HTTPS,
        Attributes={"RedrivePolicy": '{"deadLetterTargetArn": "arn:aws:sqs:eu-west-1:1:dlq"}'},
    )
    assert other_region == "InvalidParameter"


async def test_a_confirmation_with_an_expired_token_is_refused(sns: Sns) -> None:
    await make_topic(sns, "orders")
    await sns.ok("Subscribe", TopicArn=topic_arn("orders"), Protocol="https", Endpoint=HTTPS)
    token = await pending_token(sns, "orders")
    async with sns.sessions.begin() as session:
        row = await session.scalar(
            select(CloudSubscription).where(CloudSubscription.token == token)
        )
        assert row is not None
        row.token_until = datetime.now(UTC) - timedelta(minutes=1)
    code = await sns.code("ConfirmSubscription", TopicArn=topic_arn("orders"), Token=token)
    assert code == "InvalidParameter"


async def test_a_list_of_subscriptions_is_paged_with_a_next_token(
    sns: Sns, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(amazon_subs, "PAGE", 2)
    await make_topic(sns, "orders")
    for host in ("93.184.216.34", "93.184.216.35", "93.184.216.36"):
        await sns.ok(
            "Subscribe",
            TopicArn=topic_arn("orders"),
            Protocol="https",
            Endpoint=f"https://{host}/h",
        )
    first = await sns.ok("ListSubscriptions")
    assert len(list(first.iter("member"))) == 2
    token = first.findtext(".//NextToken")
    assert token
    rest = await sns.ok("ListSubscriptions", NextToken=token)
    assert len(list(rest.iter("member"))) == 1
    assert rest.findtext(".//NextToken") is None


async def test_the_topic_of_a_subscription_must_be_the_one_named(sns: Sns) -> None:
    await make_topic(sns, "orders")
    made = await sns.ok("Subscribe", TopicArn=topic_arn("orders"), Protocol="https", Endpoint=HTTPS)
    arn = made.findtext(".//SubscriptionArn") or ""
    wrong = arn.replace(":orders:", ":billing:")
    assert await sns.code("GetSubscriptionAttributes", SubscriptionArn=wrong) == "NotFound"


async def test_an_action_sns_does_not_have_is_refused_with_its_name(sns: Sns) -> None:
    status, root = await sns.call("NoSuchAction")
    assert status == 400
    assert root.findtext("Error/Code") == "InvalidAction"
    assert "NoSuchAction is not an SNS action" in (root.findtext("Error/Message") or "")


async def test_a_delivery_policy_is_stored_and_shown(sns: Sns) -> None:
    policy = '{"healthyRetryPolicy": {"numRetries": 3}}'
    await sns.ok("CreateTopic", Name="orders", Attributes={"DeliveryPolicy": policy})
    shown = attributes_of(await sns.ok("GetTopicAttributes", TopicArn=topic_arn("orders")))
    assert shown["DeliveryPolicy"] == policy


async def test_a_map_value_of_a_topic_attribute_in_a_form_is_refused(sns: Sns) -> None:
    status, root = await raw_call(sns, "Action=CreateTopic&Name=orders&Attributes.DisplayName.x=1")
    assert status == 400
    assert root.findtext("Error/Code") == "InvalidParameter"


async def test_a_map_value_of_a_subscription_attribute_in_a_form_is_refused(sns: Sns) -> None:
    await make_topic(sns, "orders")
    status, root = await raw_call(
        sns,
        "Action=Subscribe&Version=2010-03-31"
        f"&TopicArn={topic_arn('orders')}&Protocol=https&Endpoint={HTTPS}"
        "&Attributes.FilterPolicy.x=1",
    )
    assert status == 400
    assert root.findtext("Error/Code") == "InvalidParameter"


async def test_an_https_subscription_needs_an_https_address_even_when_http_is_allowed(
    sns: Sns, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sns.settings, "cloud_push_local", True)
    await make_topic(sns, "orders")
    code = await sns.code(
        "Subscribe",
        TopicArn=topic_arn("orders"),
        Protocol="https",
        Endpoint="http://93.184.216.34/hook",
    )
    assert code == "InvalidParameter"
