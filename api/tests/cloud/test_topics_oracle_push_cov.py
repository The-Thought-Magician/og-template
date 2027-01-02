"""Oracle Notifications to email: with the email switch on, a subscription to an address queues its
confirmation and each message as an email, with the topic's name as the subject when the publish
sends none."""

import re

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.cloud.server import create_app

from .test_topics_oracle_notify import SUBS, push_rows, topic
from .topics_oracle_support import COMPARTMENT, Api, api, oracle_app  # noqa: F401


@pytest.fixture
def cloud_settings(cloud_settings: config.Settings) -> config.Settings:
    """Email pushes are on for this module, as a deployment that sets CLOUD_TOPIC_EMAIL does."""
    return cloud_settings.model_copy(update={"cloud_topic_email": True})


async def test_an_email_subscription_gets_mail_only_after_its_confirmation(
    api: Api, oracle_app: FastAPI
) -> None:
    topic_id = await topic(api, "mailing")
    made = await api.send(
        "POST",
        SUBS,
        {
            "topicId": topic_id,
            "compartmentId": COMPARTMENT,
            "protocol": "EMAIL",
            "endpoint": "reader@example.com",
        },
    )
    assert made.status_code == 200, made.text
    sub = made.json()
    [asked] = [row for row in await push_rows(oracle_app) if row.request.get("email")]
    assert asked.request["subject"] == "Confirm"
    token = re.search(r"token=([^&\s]+)", asked.body.decode())
    assert token is not None
    confirmed = await api.send(
        "GET",
        f"{SUBS}/{sub['id']}/confirmation",
        query=f"token={token.group(1)}&protocol=EMAIL",
        sign=False,
    )
    assert confirmed.status_code == 200, confirmed.text
    published = await api.send(
        "POST", f"/20181201/topics/{topic_id}/messages", {"body": "news today"}
    )
    assert published.status_code == 200, published.text
    rows = [row for row in await push_rows(oracle_app) if row.request.get("email")]
    subjects = sorted(str(row.request["subject"]) for row in rows)
    assert subjects == ["Confirm", "mailing"]
    assert {row.request["email"] for row in rows} == {"reader@example.com"}


async def test_a_publish_to_an_email_subscription_is_refused_once_email_is_switched_off(
    api: Api, oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    topic_id = await topic(api, "off-later")
    made = await api.send(
        "POST",
        SUBS,
        {
            "topicId": topic_id,
            "compartmentId": COMPARTMENT,
            "protocol": "EMAIL",
            "endpoint": "reader@example.com",
        },
    )
    assert made.status_code == 200, made.text
    [asked] = [row for row in await push_rows(oracle_app) if row.request.get("email")]
    token = re.search(r"token=([^&\s]+)", asked.body.decode())
    assert token is not None
    confirmed = await api.send(
        "GET",
        f"{SUBS}/{made.json()['id']}/confirmation",
        query=f"token={token.group(1)}&protocol=EMAIL",
        sign=False,
    )
    assert confirmed.status_code == 200, confirmed.text
    off_app = create_app(cloud_settings.model_copy(update={"cloud_topic_email": False}))
    transport = httpx.ASGITransport(off_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        off = Api(http, api.private, api.key)
        published = await off.send(
            "POST", f"/20181201/topics/{topic_id}/messages", {"body": "news today"}
        )
    assert published.status_code == 400, published.text
    assert "Email pushes are off" in published.text


async def test_an_email_subscription_needs_an_address_with_no_space_in_it(api: Api) -> None:
    topic_id = await topic(api, "addresses")
    for endpoint in ("no-at-sign", "two words@example.com"):
        refused = await api.send(
            "POST",
            SUBS,
            {
                "topicId": topic_id,
                "compartmentId": COMPARTMENT,
                "protocol": "EMAIL",
                "endpoint": endpoint,
            },
        )
        assert refused.status_code == 400, endpoint
        assert "endpoint must be an email address" in refused.text
