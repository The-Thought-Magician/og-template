"""The administration calls that the other admin tests do not reach: the namespace, bad and old
tokens, topics and their subscriptions, rules with tags, forwarding targets, and idle topics."""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import quote_plus

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud.bus.admin import Admin, Call, delete_idle
from app.cloud.bus.broker import SCOPE
from app.cloud.bus.nodes import CLOUD
from app.config import Settings
from app.models import CloudFeed, CloudTopic

from .test_bus_admin import (
    EXPIRY,
    RESOURCE,
    SECRET,
    add_key,
    auth_for,
    description,
    make_feed,
    rule_body,
    unique,
    wrap,
)


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def signed(key: str, expiry: str) -> dict[str, str]:
    """A SAS header signed with the key's secret for the given expiry."""
    digest = hmac.new(SECRET, (quote_plus(RESOURCE) + "\n" + expiry).encode(), hashlib.sha256)
    signature = quote_plus(base64.b64encode(digest.digest()).decode())
    token = f"sr={quote_plus(RESOURCE)}&sig={signature}&se={expiry}&skn={key}"
    return {"authorization": f"SharedAccessSignature {token}"}


async def test_the_namespace_info_is_answered_to_a_signed_call(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    reply = await api.answer(Call("GET", "/$namespaceinfo", auth))
    assert reply.status == 200
    assert "<Status>Active</Status>" in reply.body


async def test_a_sas_header_missing_its_expiry_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    key = await add_key(sessions, cloud_settings)
    header = {"authorization": f"SharedAccessSignature sr={quote_plus(RESOURCE)}&skn={key}"}
    reply = await api.answer(Call("GET", "/any", header))
    assert reply.status == 401
    assert "The SAS token is not whole." in reply.body


async def test_a_sas_header_whose_expiry_is_not_a_time_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    key = await add_key(sessions, cloud_settings)
    reply = await api.answer(Call("GET", "/any", signed(key, "soon")))
    assert reply.status == 401
    assert "The token expiry is not a time." in reply.body


async def test_an_expired_sas_header_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    key = await add_key(sessions, cloud_settings)
    reply = await api.answer(Call("GET", "/any", signed(key, "1000000000")))
    assert reply.status == 401
    assert "The token has expired." in reply.body


async def test_a_sas_header_with_a_wrong_signature_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    key = await add_key(sessions, cloud_settings)
    header = {
        "authorization": (
            f"SharedAccessSignature sr={quote_plus(RESOURCE)}&sig=bad&se={EXPIRY}&skn={key}"
        )
    }
    reply = await api.answer(Call("GET", "/any", header))
    assert reply.status == 401
    assert "The signature is not right." in reply.body


async def test_a_topic_is_read_and_an_unsupported_method_on_it_is_405(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("top")
    made = await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    assert made.status == 201
    got = await api.answer(Call("GET", f"/{topic}", auth))
    assert got.status == 200
    assert f"/{topic}" in got.body
    assert (await api.answer(Call("POST", f"/{topic}", auth))).status == 405


async def test_a_put_without_a_description_or_with_a_bad_name_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    no_description = await api.answer(Call("PUT", f"/{unique('nd')}", auth, wrap("<Other/>")))
    assert no_description.status == 400
    bad_name = await api.answer(Call("PUT", "/-not-valid", auth, description("QueueDescription")))
    assert bad_name.status == 400


async def test_a_queue_name_with_a_slash_is_not_a_queue(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    assert (await api.answer(Call("GET", "/a%2Fb", auth))).status == 404


async def test_a_kind_that_does_not_match_the_entity_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    queue = unique("kq")
    await api.answer(Call("PUT", f"/{queue}", auth, description("QueueDescription")))
    as_topic = await api.answer(Call("PUT", f"/{queue}", auth, description("TopicDescription")))
    assert as_topic.status == 400
    assert "does not match" in as_topic.body


async def test_a_topic_is_updated_with_its_current_tag_and_a_stale_tag_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("tu")
    made = await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    etag = made.headers["ETag"].strip('"')
    stale = await api.answer(
        Call("PUT", f"/{topic}", {**auth, "if-match": '"old"'}, description("TopicDescription"))
    )
    assert stale.status == 412
    fresh = await api.answer(
        Call(
            "PUT",
            f"/{topic}",
            {**auth, "if-match": f'"{etag}"'},
            description("TopicDescription", ("DefaultMessageTimeToLive", "PT1H")),
        )
    )
    assert fresh.status == 200
    assert "<DefaultMessageTimeToLive>PT1H</DefaultMessageTimeToLive>" in fresh.body


async def test_a_topic_and_its_subscriptions_are_deleted_together(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("td")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    assert (await api.answer(Call("DELETE", f"/{topic}", auth))).status == 200
    assert (await api.answer(Call("GET", f"/{topic}", auth))).status == 404
    assert (await api.answer(Call("GET", f"/{topic}/Subscriptions/s1", auth))).status == 404


async def test_deleting_a_name_that_is_not_there_is_404(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    assert (await api.answer(Call("DELETE", f"/{unique('gone')}", auth))).status == 404


async def test_the_topics_are_listed_under_resources(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("lt")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    listed = await api.answer(Call("GET", "/$Resources/topics", auth))
    assert listed.status == 200
    assert f"/{topic}" in listed.body


async def test_a_topics_subscriptions_are_listed_a_page_at_a_time(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("ls")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    for name in ("alpha", "beta"):
        await api.answer(
            Call(
                "PUT",
                f"/{topic}/Subscriptions/{name}",
                auth,
                description("SubscriptionDescription"),
            )
        )
    page = await api.answer(Call("GET", f"/{topic}/Subscriptions?$skip=1&$top=1", auth))
    assert page.status == 200
    assert page.body.count("<entry xmlns") == 1
    assert "beta" in page.body and "alpha" not in page.body


async def test_a_subscription_is_read_deleted_and_refused_a_second_delete(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("sd")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    got = await api.answer(Call("GET", f"/{topic}/Subscriptions/s1", auth))
    assert got.status == 200
    assert "s1" in got.body
    assert (await api.answer(Call("DELETE", f"/{topic}/Subscriptions/s1", auth))).status == 200
    assert (await api.answer(Call("DELETE", f"/{topic}/Subscriptions/s1", auth))).status == 404
    assert (await api.answer(Call("GET", f"/{topic}/Subscriptions/s1", auth))).status == 404


async def test_a_subscription_of_a_missing_topic_or_with_an_odd_method_or_name_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    missing = await api.answer(Call("GET", f"/{unique('nt')}/Subscriptions/s1", auth))
    assert missing.status == 404
    topic = unique("sm")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    assert (await api.answer(Call("POST", f"/{topic}/Subscriptions/s1", auth))).status == 405
    bad_name = await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/-bad", auth, description("SubscriptionDescription"))
    )
    assert bad_name.status == 400
    no_description = await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, wrap("<Other/>"))
    )
    assert no_description.status == 400


async def test_a_subscription_is_updated_only_with_its_current_tag(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("su")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    made = await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    etag = made.headers["ETag"].strip('"')
    untagged = await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    assert untagged.status == 409
    stale = await api.answer(
        Call(
            "PUT",
            f"/{topic}/Subscriptions/s1",
            {**auth, "if-match": '"old"'},
            description("SubscriptionDescription"),
        )
    )
    assert stale.status == 412
    fresh = await api.answer(
        Call(
            "PUT",
            f"/{topic}/Subscriptions/s1",
            {**auth, "if-match": f'"{etag}"'},
            description("SubscriptionDescription", ("MaxDeliveryCount", "4")),
        )
    )
    assert fresh.status == 200
    assert "<MaxDeliveryCount>4</MaxDeliveryCount>" in fresh.body


async def test_a_subscription_is_found_only_under_its_own_topic(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic, other = unique("rt"), unique("ro")
    for name in (topic, other):
        await api.answer(Call("PUT", f"/{name}", auth, description("TopicDescription")))
    await api.answer(
        Call("PUT", f"/{other}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    absent = await api.answer(Call("GET", f"/{topic}/Subscriptions/nope/Rules", auth))
    assert absent.status == 404
    wrong_topic = await api.answer(Call("GET", f"/{topic}/Subscriptions/s1/Rules", auth))
    assert wrong_topic.status == 404


async def test_a_subscription_path_with_an_unknown_part_after_the_name_is_404(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("up")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    assert (await api.answer(Call("GET", f"/{topic}/Subscriptions/s1/other", auth))).status == 404


async def test_rules_refuse_an_odd_method_and_a_body_without_a_rule(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("rr")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    rules = f"/{topic}/Subscriptions/s1/Rules"
    assert (await api.answer(Call("POST", rules, auth))).status == 405
    assert (await api.answer(Call("GET", f"{rules}/nope", auth))).status == 404
    put = await api.answer(Call("PUT", f"{rules}/big", auth, rule_body("size > 3")))
    assert put.status == 201
    assert (await api.answer(Call("POST", f"{rules}/big", auth))).status == 405
    no_rule = await api.answer(Call("PUT", f"{rules}/big", auth, wrap("<Other/>")))
    assert no_rule.status == 400


async def test_a_rule_is_updated_only_with_its_current_tag(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("ru")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    rule = f"/{topic}/Subscriptions/s1/Rules/big"
    made = await api.answer(Call("PUT", rule, auth, rule_body("size > 3")))
    etag = made.headers["ETag"].strip('"')
    untagged = await api.answer(Call("PUT", rule, auth, rule_body("size > 4")))
    assert untagged.status == 409
    stale = await api.answer(
        Call("PUT", rule, {**auth, "if-match": '"old"'}, rule_body("size > 4"))
    )
    assert stale.status == 412
    fresh = await api.answer(
        Call("PUT", rule, {**auth, "if-match": f'"{etag}"'}, rule_body("size > 4"))
    )
    assert fresh.status == 200
    assert "size &gt; 4" in fresh.body


async def test_a_forwarding_target_the_key_cannot_see_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings, prefix="app-"))
    forwarded = await api.answer(
        Call(
            "PUT",
            f"/app-{unique('fw')}",
            auth,
            description("QueueDescription", ("ForwardTo", unique("other"))),
        )
    )
    assert forwarded.status == 401


async def test_a_forwarding_target_that_is_not_there_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    missing = await api.answer(
        Call(
            "PUT",
            f"/{unique('fm')}",
            auth,
            description("QueueDescription", ("ForwardTo", unique("nowhere"))),
        )
    )
    assert missing.status == 400
    assert "is not found" in missing.body


async def test_a_subscription_may_forward_to_a_topic_but_a_dead_letter_may_not(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    target, topic = unique("ft"), unique("tp")
    await api.answer(Call("PUT", f"/{target}", auth, description("TopicDescription")))
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    to_topic = await api.answer(
        Call(
            "PUT",
            f"/{topic}/Subscriptions/s1",
            auth,
            description("SubscriptionDescription", ("ForwardTo", target)),
        )
    )
    assert to_topic.status == 201
    dead_to_topic = await api.answer(
        Call(
            "PUT",
            f"/{unique('dq')}",
            auth,
            description("QueueDescription", ("ForwardDeadLetteredMessagesTo", target)),
        )
    )
    assert dead_to_topic.status == 400


@pytest.mark.parametrize(
    ("element", "value"),
    [
        ("RequiresSession", "maybe"),
        ("MaxDeliveryCount", "many"),
        ("Status", "Paused"),
    ],
)
async def test_a_setting_that_is_not_its_kind_or_a_status_that_is_not_known_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, element: str, value: str
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    reply = await api.answer(
        Call("PUT", f"/{unique('bad')}", auth, description("QueueDescription", (element, value)))
    )
    assert reply.status == 400


async def test_an_idle_topic_is_deleted_with_its_subscriptions(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("it")
    await api.answer(
        Call(
            "PUT",
            f"/{topic}",
            auth,
            description("TopicDescription", ("AutoDeleteOnIdle", "PT1M")),
        )
    )
    await api.answer(
        Call("PUT", f"/{topic}/Subscriptions/s1", auth, description("SubscriptionDescription"))
    )
    later = datetime.now(UTC) + timedelta(days=1)
    assert topic in await delete_idle(sessions, later)
    async with sessions.begin() as db:
        topics = set((await db.scalars(select(CloudTopic.name))).all())
        subs = set((await db.scalars(select(CloudFeed.name))).all())
    assert topic not in topics
    assert f"{topic}/Subscriptions/s1" not in subs


async def test_a_queue_with_no_dead_letter_queue_is_deleted_all_the_same(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    name = unique("nd")
    await make_feed(sessions, name)
    assert (await api.answer(Call("DELETE", f"/{name}", auth))).status == 200
    assert (await api.answer(Call("GET", f"/{name}", auth))).status == 404


async def test_a_subscription_with_no_dead_letter_queue_is_deleted_all_the_same(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    topic = unique("nt")
    await api.answer(Call("PUT", f"/{topic}", auth, description("TopicDescription")))
    async with sessions.begin() as db:
        topic_id = (await db.scalars(select(CloudTopic.id).where(CloudTopic.name == topic))).one()
        db.add(
            CloudFeed(
                cloud=CLOUD,
                scope=SCOPE,
                name=f"{topic}/Subscriptions/bare",
                topic_id=topic_id,
                settings={},
            )
        )
    assert (await api.answer(Call("DELETE", f"/{topic}/Subscriptions/bare", auth))).status == 200


async def test_a_queue_may_forward_to_a_queue_that_is_there(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    api = Admin(sessions, cloud_settings)
    auth = auth_for(await add_key(sessions, cloud_settings))
    target = unique("fq")
    await api.answer(Call("PUT", f"/{target}", auth, description("QueueDescription")))
    made = await api.answer(
        Call(
            "PUT",
            f"/{unique('src')}",
            auth,
            description("QueueDescription", ("ForwardTo", target), ("RequiresSession", "true")),
        )
    )
    assert made.status == 201
    assert "<RequiresSession>true</RequiresSession>" in made.body
