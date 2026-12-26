import json
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest

from app.assistant.channel import Pressed, Said
from app.assistant.telegram import Telegram, parts
from app.platforms import PlatformError

TOKEN = "123:test-token"


def bot(
    answer: Callable[[int], httpx.Response | Exception],
) -> tuple[Telegram, list[tuple[str, dict[str, Any]]]]:
    calls: list[tuple[str, dict[str, Any]]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append((str(request.url), json.loads(request.content)))
        found = answer(len(calls))
        if isinstance(found, Exception):
            raise found
        return found

    return Telegram(httpx.AsyncClient(transport=httpx.MockTransport(handle)), TOKEN), calls


def ok(result: object) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def test_long_text_is_split_at_the_limit_in_utf16_units() -> None:
    assert parts("short") == ["short"]
    assert parts("") == []
    assert [len(p) for p in parts("a" * 9000)] == [4096, 4096, 808]
    assert [len(p) for p in parts("\U0001f600" * 3000)] == [2048, 952]
    first, second = parts("a" * 4000 + "\n" + "b" * 200)
    assert (first, second) == ("a" * 4000, "b" * 200)


async def test_a_long_approval_has_its_buttons_on_the_last_part() -> None:
    telegram, calls = bot(lambda _: ok({}))
    action = uuid4()
    await telegram.send(7, "a" * 5000, action)
    [(url, first), (_, last)] = calls
    assert url == f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    assert first == {
        "chat_id": 7,
        "text": "a" * 4096,
        "link_preview_options": {"is_disabled": True},
    }
    assert [b["callback_data"] for b in last["reply_markup"]["inline_keyboard"][0]] == [
        f"y:{action.hex}",
        f"n:{action.hex}",
    ]
    assert "parse_mode" not in last


@pytest.mark.parametrize(
    "answer",
    [
        httpx.Response(401, json={"ok": False, "description": f"bad {TOKEN}"}),
        httpx.ConnectError(f"cannot reach {TOKEN}"),
        httpx.Response(200, json={"nothing": 1}),
    ],
)
async def test_an_error_never_holds_the_token(
    answer: httpx.Response | Exception, caplog: pytest.LogCaptureFixture
) -> None:
    telegram, _ = bot(lambda _: answer)
    with pytest.raises(PlatformError) as caught:
        await telegram.send(7, "x", None)
    assert TOKEN not in f"{caught.value!r} {caught.value.__dict__} {caplog.text}"


async def test_a_failure_after_the_first_part_is_not_retryable() -> None:
    telegram, _ = bot(lambda n: ok({}) if n == 1 else httpx.Response(429, json={}))
    with pytest.raises(PlatformError) as caught:
        await telegram.send(7, "a" * 5000, None)
    assert (caught.value.http_status, caught.value.code) == (None, "partly_sent")


async def test_updates_become_what_was_said_or_pressed() -> None:
    action = uuid4()
    me = {"id": 7}
    private = {"id": 7, "type": "private"}
    message = {"message_id": 41, "from": me, "chat": private, "text": "hi"}
    result = [
        {"update_id": 1, "message": message},
        {"update_id": 2, "message": message | {"forward_origin": {"type": "user"}}},
        {"update_id": 3, "message": message | {"chat": {"id": -5, "type": "group"}}},
        {"update_id": 4, "message": message | {"via_bot": {"id": 1}}},
        {"update_id": 5, "message": {"from": me, "chat": private, "photo": []}},
        {"update_id": 6, "callback_query": {"id": "c", "from": me, "data": f"y:{action.hex}"}},
        {"update_id": 7, "callback_query": {"id": "c", "from": me, "data": "y:nonsense"}},
        {"update_id": 8, "edited_message": message},
        {"update_id": 9, "callback_query": {"id": "c", "from": me, "data": f"x:{action.hex}"}},
        # A reaction of the owner is nothing: it never approves anything.
        {"update_id": 10, "message_reaction": {"chat": private, "message_id": 41, "user": me}},
    ]
    telegram, calls = bot(lambda _: ok(result))
    events = await telegram.receive(4)
    assert events == [
        (1, Said(7, "hi", False, 41)),
        (2, Said(7, "hi", True, 41)),
        (3, None),
        (4, None),
        (5, None),
        (6, Pressed(7, action, True, "c")),
        (7, None),
        (8, None),
        (9, None),
        (10, None),
    ]
    assert calls[0][1] == {
        "offset": 4,
        "timeout": 50,
        "allowed_updates": ["message", "callback_query"],
    }
    await telegram.answer("c", "x" * 300)
    assert calls[-1][1] == {"callback_query_id": "c", "text": "x" * 200}


async def test_a_reaction_replaces_the_earlier_one_or_removes_it() -> None:
    telegram, calls = bot(lambda _: ok(True))
    await telegram.react(7, 41, "\U0001f44d")
    await telegram.react(7, 41, "")
    [(url, first), (_, last)] = calls
    assert url == f"https://api.telegram.org/bot{TOKEN}/setMessageReaction"
    assert first == {
        "chat_id": 7,
        "message_id": 41,
        "reaction": [{"type": "emoji", "emoji": "\U0001f44d"}],
    }
    assert last == {"chat_id": 7, "message_id": 41, "reaction": []}
