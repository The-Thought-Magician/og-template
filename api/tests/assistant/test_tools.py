"""What each tool does when the gate lets it run."""

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from world import Outside, actions, mail, new_conversation, rows

from app.assistant.gate import Gate
from app.assistant.inbox import body_text, html_text
from app.assistant.text import clean, visible
from app.config import Settings
from app.models import (
    AssistantAction,
    AssistantConversation,
    AssistantEvent,
    AssistantNote,
    AssistantReminder,
    MailMessage,
)

LATER = "2099-03-01T09:30"


async def approve_last(app: FastAPI, gate: Gate, owner: UUID) -> AssistantAction:
    await gate.decide(owner, (await actions(app))[-1].id, True)
    return (await actions(app))[-1]


def found(result: str) -> list[dict[str, str]]:
    return json.loads(result)["written_by_others"]


def opened(result: str) -> dict[str, object]:
    return json.loads(result)["written_by_others"]


async def test_events_are_listed_changed_and_deleted(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    await gate.call(
        owner,
        chat,
        "create_event",
        {
            "title": "Dentist",
            "starts_at": LATER,
            "ends_at": "2099-03-01T10:00",
            "details": "Room 2",
        },
    )
    [event] = await rows(app, AssistantEvent)
    assert event.starts_at == datetime(2099, 3, 1, 4, 0, tzinfo=UTC)  # 09:30 in Kolkata
    listed = found(
        await gate.call(
            owner, chat, "list_events", {"after": "2099-01-01T00:00", "before": "2100-01-01T00:00"}
        )
    )
    assert "Ends: Sun 01 Mar 2099 10:00" in listed[0]["event"] and "Room 2" in listed[0]["event"]
    await gate.call(
        owner,
        chat,
        "change_event",
        {"id": str(event.id), "starts_at": "2099-03-01T09:45", "details": "Room 3"},
    )
    [event] = await rows(app, AssistantEvent)
    assert (event.starts_at.minute, event.details) == (15, "Room 3")
    said = await gate.call(
        owner, chat, "change_event", {"id": str(event.id), "ends_at": "2099-01-01T00:00"}
    )
    assert "cannot end before" in said

    await gate.call(owner, chat, "delete_event", {"id": str(event.id)})
    assert "Dentist" in (await actions(app))[-1].preview
    assert len(await rows(app, AssistantEvent)) == 1
    assert (await approve_last(app, gate, owner)).status == "done"
    assert await rows(app, AssistantEvent) == []


async def test_a_delete_runs_only_on_what_the_owner_saw(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "save_note", {"content": "old"})
    [note] = await rows(app, AssistantNote)
    await gate.call(owner, chat, "delete_note", {"id": str(note.id)})
    await gate.call(owner, chat, "change_note", {"id": str(note.id), "content": "new"})
    await gate.decide(owner, (await actions(app))[1].id, True)
    [_, delete, _] = await actions(app)
    assert (delete.status, "changed since" in delete.result) == ("failed", True)
    assert len(await rows(app, AssistantNote)) == 1


@pytest.mark.parametrize("tool", ["delete_event", "delete_note", "delete_reminder"])
async def test_deleting_what_is_not_there_is_refused(
    gate: Gate, owner: UUID, chat: UUID, tool: str
) -> None:
    assert "nothing with that id" in await gate.call(owner, chat, tool, {"id": str(uuid4())})


async def test_notes_are_found_and_taint_their_reader(
    app: FastAPI, gate: Gate, owner: UUID
) -> None:
    dirty = await new_conversation(app, owner, tainted=True)
    await gate.call(owner, dirty, "save_note", {"content": "100% cotton", "kind": "note"})
    clean_chat = await new_conversation(app, owner)
    assert found(await gate.call(owner, clean_chat, "list_notes", {"query": "0_"})) == []
    [note] = found(await gate.call(owner, clean_chat, "list_notes", {"query": "100%"}))
    assert note["content"] == "100% cotton"
    async with app.state.sessions() as session:
        row = await session.get_one(AssistantConversation, clean_chat)
        assert row.tainted


async def test_reminders_are_listed_and_deleted(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    said = await gate.call(owner, chat, "create_reminder", {"text": "x", "at": "2001-01-01T00:00"})
    assert "passed" in said
    await gate.call(
        owner, chat, "create_reminder", {"text": "Gym", "at": LATER, "repeat": "weekly"}
    )
    [reminder] = found(await gate.call(owner, chat, "list_reminders", {}))
    assert "Gym" in reminder["reminder"] and "Repeats: weekly" in reminder["reminder"]
    await gate.call(owner, chat, "delete_reminder", {"id": reminder["id"]})
    await approve_last(app, gate, owner)
    assert await rows(app, AssistantReminder) == []


async def test_the_clock_tells_the_owners_time(gate: Gate, owner: UUID, chat: UUID) -> None:
    assert "(Asia/Kolkata)" in await gate.call(owner, chat, "current_time", {})


REPLY = (
    b"From: Ann <ann@example.com>\r\nSubject: Lunch\r\nMessage-ID: <two@example.com>\r\n"
    b"References: <one@example.com>\r\n\r\nFriday?\r\n"
)


@pytest.mark.parametrize(
    ("raw", "in_reply_to", "references"),
    [
        (REPLY, "<two@example.com>", "<one@example.com> <two@example.com>"),
        (
            b"Message-ID: <b@x>\r\nIn-Reply-To: <a@x>\r\n\r\nhi",
            "<b@x>",
            "<a@x> <b@x>",
        ),
        (b"Subject: no id\r\n\r\nhi", None, None),
    ],
)
async def test_a_reply_carries_the_right_headers(
    app: FastAPI, gate: Gate, outside: Outside, owner: UUID, chat: UUID,
    raw: bytes, in_reply_to: str | None, references: str | None,
) -> None:  # fmt: skip
    mail_id = await mail(app, raw, sender="ann@example.com")
    arguments = {"to": "ann@example.com", "subject": "Re: Lunch", "body": "Yes"}
    await gate.call(owner, chat, "send_email", arguments | {"reply_to": str(mail_id)})
    assert "A reply to mail from" in (await actions(app))[-1].preview
    await approve_last(app, gate, owner)
    [sent] = outside.sent
    assert (sent.in_reply_to, sent.references) == (in_reply_to, references)


async def test_when_a_reply_is_not_possible(
    app: FastAPI, gate: Gate, settings: Settings, outside: Outside, owner: UUID, chat: UUID
) -> None:
    arguments = {"to": "ann@example.com", "subject": "s", "body": "b"}
    mail_id = str(await mail(app, REPLY))
    missing = await gate.call(owner, chat, "send_email", arguments | {"reply_to": str(uuid4())})
    assert "no mail with that id" in missing
    await gate.call(owner, chat, "send_email", arguments | {"reply_to": mail_id})
    outside.reply_headers = False
    assert (await approve_last(app, gate, owner)).status == "failed"
    said = await gate.call(owner, chat, "send_email", arguments | {"reply_to": mail_id})
    assert "cannot send replies" in said
    without = Gate(app.state.sessions, settings, gate.registry, None)
    assert "not set up" in await without.call(owner, chat, "send_email", arguments)
    assert outside.sent == []


async def test_the_preview_shows_hidden_characters(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    body = "pay \u202e001$ now"
    await gate.call(
        owner, chat, "send_email", {"to": "a@example.com", "subject": "s", "body": body}
    )
    assert "pay [U+202E]001$ now" in (await actions(app))[-1].preview
    assert (await actions(app))[-1].arguments["body"] == body


async def test_an_address_must_be_ascii(gate: Gate, owner: UUID, chat: UUID) -> None:
    arguments = {"to": "bob@ex\u0430mple.com", "subject": "s", "body": "b"}
    assert "ASCII" in await gate.call(owner, chat, "send_email", arguments)


async def test_mail_is_searched_and_read(app: FastAPI, gate: Gate, owner: UUID, chat: UUID) -> None:
    attached = (
        b"From: shop@example.com\r\nTo: me@example.com\r\nSubject: Bill\r\n"
        b'Content-Type: multipart/mixed; boundary="b"\r\n\r\n--b\r\n\r\nTotal 40\r\n--b\r\n'
        b'Content-Disposition: attachment; filename="bill.pdf"\r\n\r\nx\r\n'
        b"--b\r\nContent-Disposition: attachment\r\n\r\ny\r\n--b--\r\n"
    )
    mail_id = await mail(app, attached, sender="shop@example.com", subject="Bill")
    await mail(app, b"Subject: other\r\n\r\nnothing", subject="other")
    for number in range(3):
        await mail(app, b"Subject: x\r\n\r\ntotal", subject=f"x{number}")
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(MailMessage)
            .where(MailMessage.id == mail_id)
            .values(received_at=datetime(2020, 1, 1, tzinfo=UTC))
        )
    matches = found(await gate.call(owner, chat, "search_mail", {"query": "TOTAL", "limit": 3}))
    assert [m["subject"] for m in matches] != [] and len(matches) == 3
    [bill] = found(await gate.call(owner, chat, "search_mail", {"query": "total 40"}))
    message = opened(await gate.call(owner, chat, "read_mail", {"id": bill["id"]}))
    assert message["attachments"] == ["bill.pdf", "unnamed"]
    assert (message["to"], str(message["text"]).strip(), message["cut"]) == (
        "me@example.com",
        "Total 40",
        False,
    )
    assert "no mail" in await gate.call(owner, chat, "read_mail", {"id": str(uuid4())})


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (b"Content-Type: image/png\r\n\r\nxx", ""),
        (
            b"Content-Type: text/plain; charset=nonsense\r\n\r\nhi",
            "This message could not be read.",
        ),
        (b"Content-Type: text/html\r\n\r\n<p>a<br>b</p>", "a\nb"),
    ],
)
def test_the_text_of_a_message(raw: bytes, expected: str) -> None:
    assert body_text(raw).strip() == expected


def test_html_keeps_only_what_a_reader_would_see() -> None:
    html = (
        "<head><title>t</title><style>x{}</style></head><body><div>one</div></span>"
        '<p style="visibility: hidden"><b>no</b></p><img src="http://x/y"><ul><li>two</li></ul>'
        '<font style="font-size:0">no</font><i style="font-size:0.9em">three</i>'
        "<script>alert(1)</script></body>"
    )
    assert html_text(html).split() == ["one", "two", "three"]


async def test_a_header_that_cannot_be_parsed_reads_as_empty(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    mail_id = await mail(app, b"Subject: s\r\n\r\nhi")

    def broken(_: bytes) -> None:
        raise ValueError("bad")

    monkeypatch.setattr("app.assistant.inbox._parsed", broken)
    message = opened(await gate.call(owner, chat, "read_mail", {"id": str(mail_id)}))
    assert (message["subject"], message["attachments"]) == ("", [])


def test_stored_text_is_cleaned_everywhere() -> None:
    assert clean({"a\0": ["b\ud800c", 1, None]}) == {"a": ["bc", 1, None]}
    assert visible("a\tb\nc\u200bd") == "a\tb\nc[U+200B]d"


async def test_a_year_out_of_range_is_refused(gate: Gate, owner: UUID, chat: UUID) -> None:
    said = await gate.call(
        owner, chat, "create_event", {"title": "x", "starts_at": "9999-12-31T23:00"}
    )
    assert "between 2000 and 2200" in said


async def test_an_event_can_be_renamed_and_listed_without_an_end(
    app: FastAPI, gate: Gate, owner: UUID, chat: UUID
) -> None:
    await gate.call(owner, chat, "create_event", {"title": "A", "starts_at": LATER})
    [event] = await rows(app, AssistantEvent)
    await gate.call(owner, chat, "change_event", {"id": str(event.id), "title": "B"})
    [listed] = found(await gate.call(owner, chat, "list_events", {}))
    assert listed["event"].startswith("B\nStarts:") and "Ends" not in listed["event"]
