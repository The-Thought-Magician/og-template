"""The sender's edges: an address with no name or that does not resolve is refused, a reply with a
body is read up to its limit, a push whose row is gone or whose answer cannot be recorded is left
as it is, an email push is refused when email is off when it goes, and the app's mail sender
writes each email. Full address and queue slots are checked by the rounds that hold pushes back."""

import asyncio
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import delete

from app import config
from app.automations.web import MAX_BYTES
from app.cloud.topics import push
from app.models import CloudFeed, CloudPush

from .test_topics_base import NOW, Sessions, push_row, queue_push
from .test_topics_base import fake_https as fake_https
from .test_topics_base import sessions as sessions

PUBLIC = "https://93.184.216.34/hook"


def test_an_address_with_no_name_in_it_is_refused() -> None:
    with pytest.raises(push.PushRefused, match=push.NO_NAME):
        push.split_url("https:///hook", False)


async def test_an_address_that_does_not_resolve_is_refused_as_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def no_such_host(*args: Any, **kwargs: Any) -> None:
        raise socket.gaierror("no such host")

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", no_such_host)
    with pytest.raises(push.PushRefused, match=push.NOT_FOUND):
        await push._address("nowhere.example", 443, False)


async def test_a_reply_with_a_body_is_read_and_its_status_decides_the_push(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    fake_https["handler"] = lambda request: httpx.Response(200, content=b"ok")
    small_id = await queue_push(sessions, cloud_settings, url=PUBLIC)
    await push.tick(sessions, cloud_settings, NOW)
    assert await push_row(sessions, small_id) is None

    fake_https["handler"] = lambda request: httpx.Response(200, content=b"x" * (MAX_BYTES * 2))
    big_id = await queue_push(sessions, cloud_settings, url="https://93.184.216.35/hook")
    await push.tick(sessions, cloud_settings, NOW)
    assert await push_row(sessions, big_id) is None


async def test_a_row_gone_before_its_answer_is_not_recorded_and_nothing_fails(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    push_id = await queue_push(sessions, cloud_settings)
    row = await push_row(sessions, push_id)
    assert row is not None
    snap = push._snap(row)
    async with sessions.begin() as session:
        await session.execute(delete(CloudPush).where(CloudPush.id == push_id))
    await push._record(sessions, snap, 200, False, NOW)
    assert await push_row(sessions, push_id) is None


async def test_a_push_whose_answer_cannot_be_recorded_stays_leased_and_logs_only_its_type(
    sessions: Sessions,
    cloud_settings: config.Settings,
    fake_https: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def broken(*args: Any) -> None:
        raise RuntimeError("the row hunter2 is locked")

    monkeypatch.setattr(push, "_record", broken)
    push_id = await queue_push(sessions, cloud_settings)
    await push.tick(sessions, cloud_settings, NOW)
    row = await push_row(sessions, push_id)
    assert row is not None
    assert row.state == "waiting"
    assert "push not recorded: RuntimeError" in caplog.text
    assert "hunter2" not in caplog.text


async def test_an_email_push_is_refused_when_email_is_switched_off_before_it_goes(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    on = cloud_settings.model_copy(update={"cloud_topic_email": True})
    async with sessions.begin() as session:
        row = await push.enqueue(
            session,
            cloud="amazon",
            request={"email": "a@example.com"},
            body=b"hi",
            retry=push.Retry(first=1, largest=1),
            answers=push.Answers(ok=((200, 299),)),
            settings=on,
            now=NOW,
        )
        push_id = row.id
    await push.tick(sessions, cloud_settings, NOW)
    row_after = await push_row(sessions, push_id)
    assert row_after is not None
    assert (row_after.state, row_after.last_status) == ("dead", None)


async def test_the_app_mail_sender_writes_each_push_email_to_the_outbox(
    cloud_settings: config.Settings,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("EMAIL_OUTBOX", str(tmp_path / "outbox"))
    settings = cloud_settings.model_copy(
        update={"cloud_topic_email": True, "email_provider": "outbox"}
    )
    async with httpx.AsyncClient() as http:
        send = push.mailer_for(settings, http)
        assert send is not None
        await send({"email": "a@example.com", "subject": "Hello"}, b"the body")
    [written] = list((tmp_path / "outbox").glob("*.eml"))
    text = written.read_text()
    assert "To: a@example.com" in text
    assert "Subject: Hello" in text
    assert "the body" in text


async def test_pushes_to_one_address_over_its_slots_are_held_and_all_go_in_the_end(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    calls: list[str] = []
    fake_https["handler"] = lambda request: calls.append(str(request.url)) or httpx.Response(200)
    ids = [
        await queue_push(sessions, cloud_settings, url=f"{PUBLIC}{number}")
        for number in range(push.PER_ADDRESS + 1)
    ]
    await push.tick(sessions, cloud_settings, NOW)
    assert len(calls) == push.PER_ADDRESS + 1
    for push_id in ids:
        assert await push_row(sessions, push_id) is None


async def test_pushes_of_one_queue_over_its_concurrency_are_held_and_all_go_in_the_end(
    sessions: Sessions, cloud_settings: config.Settings, fake_https: dict[str, Any]
) -> None:
    calls: list[str] = []
    fake_https["handler"] = lambda request: calls.append(str(request.url)) or httpx.Response(200)
    async with sessions.begin() as session:
        feed = CloudFeed(cloud="amazon", scope="", name="slow", settings={"max_concurrent": 1})
        session.add(feed)
        await session.flush()
        feed_id = feed.id
    first = await queue_push(sessions, cloud_settings, url=PUBLIC, feed_id=feed_id)
    second = await queue_push(
        sessions, cloud_settings, url="https://93.184.216.35/hook", feed_id=feed_id
    )
    await push.tick(sessions, cloud_settings, NOW)
    assert len(calls) == 2
    assert await push_row(sessions, first) is None
    assert await push_row(sessions, second) is None
