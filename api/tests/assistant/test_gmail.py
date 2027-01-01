"""The Gmail tools, run through the gate against a fake Gmail that answers as Google's examples.
Every call passes the gate, and every approval is pressed by the owner, as in the app."""

import base64
import json
from email import message_from_bytes, policy
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from world import OWNER, Outside, actions, new_conversation, rows

from app.assistant import google_api
from app.assistant.gate import Gate, Refused
from app.assistant.google_api import Google
from app.assistant.toolbox import toolbox
from app.config import Settings
from app.models import AssistantConversation, AssistantGrant

WAITING = "This needs the owner's approval. It has NOT happened."

TOKEN = {"access_token": "test-access", "expires_in": 3600}


def b64(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode()).decode()


def message(subject: str, text: str, mime: str = "text/plain", **extra: object) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "mimeType": mime,
        "headers": [
            {"name": "From", "value": "Ada <ada@example.com>"},
            {"name": "To", "value": OWNER},
            {"name": "Subject", "value": subject},
            {"name": "Date", "value": "Fri, 1 Jan 2027 10:00:00 +0530"},
        ],
        "body": {"data": b64(text)},
    }
    payload.update(extra)
    return {"payload": payload}


def threaded(subject: str, text: str, ids: dict[str, str]) -> dict[str, Any]:
    found = message(subject, text)
    found["payload"]["headers"] += [{"name": name, "value": value} for name, value in ids.items()]
    return found


def draft_with(
    draft_id: str, headers: list[tuple[str, str]], text: str, thread: str = ""
) -> dict[str, Any]:
    payload = {
        "mimeType": "text/plain",
        "headers": [{"name": name, "value": value} for name, value in headers],
        "body": {"data": b64(text)},
    }
    return {"id": f"m-{draft_id}", "threadId": thread, "payload": payload}


def decode(raw: str) -> str:
    return base64.urlsafe_b64decode(raw).decode()


class Gmail:
    """A fake Gmail. It keeps what was sent to it, and answers from what it holds."""

    def __init__(self) -> None:
        self.log: list[tuple[str, str, Any]] = []
        self.threads: dict[str, dict[str, Any]] = {}
        self.labels: dict[str, set[str]] = {}
        self.drafts: dict[str, dict[str, Any]] = {}
        self.answers: dict[str, int] = {}
        self.label_list: list[dict[str, str]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        if str(request.url).startswith(google_api.TOKEN):
            return httpx.Response(200, json=TOKEN)
        path = request.url.path.removeprefix("/gmail/v1/users/me/")
        body: object = json.loads(request.content) if request.content else None
        self.log.append((request.method, path, body))
        for prefix, status in self.answers.items():
            if path.startswith(prefix):
                return httpx.Response(status, json={})
        return self.answer(request, path, body)

    def answer(self, request: httpx.Request, path: str, body: object) -> httpx.Response:
        parts = path.split("/")
        if path == "labels":
            return httpx.Response(200, json={"labels": self.label_list})
        if path == "threads":
            found = [{"id": key, "snippet": "Hi"} for key in self.threads]
            return httpx.Response(200, json={"threads": found} if found else {})
        if parts[0] == "threads" and len(parts) == 2:
            if request.url.params.get("format") == "minimal":
                labels = sorted(self.labels.get(parts[1], set()))
                return httpx.Response(200, json={"messages": [{"labelIds": labels}]})
            return httpx.Response(200, json=self.threads[parts[1]])
        if parts[0] == "threads" and parts[2] == "modify":
            current = self.labels.get(parts[1], set())
            current |= set(body["addLabelIds"])  # type: ignore[index]
            self.labels[parts[1]] = current - set(body["removeLabelIds"])  # type: ignore[index]
            return httpx.Response(200, json={})
        if path == "drafts" and request.method == "POST":
            self.store_draft("d-new", body)  # type: ignore[arg-type]
            return httpx.Response(200, json={"id": "d-new"})
        if path == "drafts/send" or parts[0] == "threads":
            return httpx.Response(200, json={})
        if parts[0] == "drafts" and request.method == "PUT":
            self.store_draft(parts[1], body)  # type: ignore[arg-type]
            return httpx.Response(200, json={})
        draft = self.drafts[parts[1]]
        return httpx.Response(200, json={"id": parts[1], "message": draft})

    def store_draft(self, draft_id: str, body: dict[str, Any]) -> None:
        """Keeps a draft as Gmail would hold the raw message that was sent to it."""
        message = body["message"]
        mail = message_from_bytes(base64.urlsafe_b64decode(message["raw"]), policy=policy.default)
        found = [{"name": name, "value": str(value)} for name, value in mail.items()]
        payload = {
            "mimeType": "text/plain",
            "headers": found,
            "body": {"data": b64(str(mail.get_content()))},
        }
        self.drafts[draft_id] = {
            "id": f"m-{draft_id}",
            "threadId": message.get("threadId", ""),
            "payload": payload,
        }

    def draft(self, draft_id: str, to: str, subject: str, text: str) -> None:
        headers = [{"name": "To", "value": to}, {"name": "Subject", "value": subject}]
        payload = {"mimeType": "text/plain", "headers": headers, "body": {"data": b64(text)}}
        self.drafts[draft_id] = {"payload": payload}

    def sent(self, method: str, path: str) -> list[Any]:
        return [body for verb, found, body in self.log if verb == method and found == path]


@pytest.fixture
def gmail() -> Gmail:
    return Gmail()


@pytest.fixture
def google_settings(settings: Settings) -> Settings:
    settings.assistant_google_client_id = "test-client"
    settings.assistant_google_client_secret = SecretStr("test-secret")
    settings.assistant_key = SecretStr("a test key for the assistant")
    return settings


def google_for(app: FastAPI, settings: Settings, gmail: Gmail) -> Google:
    return Google(
        httpx.AsyncClient(transport=httpx.MockTransport(gmail.handle)), app.state.sessions, settings
    )


@pytest.fixture
async def mailbox(
    app: FastAPI, owner: UUID, google_settings: Settings, gmail: Gmail, outside: Outside
) -> Gate:
    google = google_for(app, google_settings, gmail)
    async with app.state.sessions.begin() as session:
        sealed = google.seal_token("test-refresh", "mail")
        session.add(AssistantGrant(user_id=owner, service="mail", sealed=sealed))
    return Gate(app.state.sessions, google_settings, toolbox(), outside, google=google)


async def last_action(app: FastAPI) -> UUID:
    return (await actions(app))[-1].id


async def test_search_lists_the_threads_and_marks_the_chat(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t1"] = {"messages": []}
    chat = await new_conversation(app, owner)
    result = await mailbox.call(owner, chat, "search_gmail", {"query": "invoice"})
    assert '"id": "t1"' in result and "written_by_others" in result
    (conversation,) = [row for row in await rows(app, AssistantConversation) if row.id == chat]
    assert conversation.tainted is True


async def test_a_search_with_no_threads_does_not_mark_the_chat(
    app: FastAPI, owner: UUID, mailbox: Gate
) -> None:
    chat = await new_conversation(app, owner)
    result = await mailbox.call(owner, chat, "search_gmail", {})
    assert "written_by_others" in result and "[]" in result
    (conversation,) = [row for row in await rows(app, AssistantConversation) if row.id == chat]
    assert conversation.tainted is False


async def test_reading_a_thread_gives_its_text_and_attachment_names(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    html = message("Plain", "<p>Hello <b>there</b></p><script>x()</script>", mime="text/html")
    mixed = {
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [{"name": "Subject", "value": "Files"}],
            "parts": [
                {"mimeType": "text/plain", "body": {"data": b64("See attached")}},
                {"mimeType": "application/pdf", "filename": "plan.pdf", "body": {}},
                {"mimeType": "text/plain", "body": {}},
            ],
        }
    }
    gmail.threads["t2"] = {"messages": [html, mixed]}
    chat = await new_conversation(app, owner)
    result = await mailbox.call(owner, chat, "read_gmail_thread", {"thread": "t2"})
    assert "Hello there" in result and "x()" not in result
    assert "See attached" in result and "plan.pdf" in result
    assert '"cut": false' in result


async def test_a_long_thread_is_cut_at_the_limit(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    long_threads = [message("Long", "a" * 15_000), message("Longer", "b" * 9_000)]
    gmail.threads["t3"] = {"messages": long_threads}
    chat = await new_conversation(app, owner)
    result = await mailbox.call(owner, chat, "read_gmail_thread", {"thread": "t3"})
    assert "a" * 15_000 in result
    assert "b" * 5_000 in result
    assert "b" * 5_001 not in result
    assert '"cut": true' in result


async def test_a_draft_is_made_without_asking_and_a_change_asks_on_a_tainted_chat(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t1"] = {
        "messages": [threaded("Hi", "Earlier", {"Message-ID": "<m1@x.example>"})]
    }
    chat = await new_conversation(app, owner, tainted=True)
    made = await mailbox.call(
        owner,
        chat,
        "make_gmail_draft",
        {"to": "ada@example.com", "subject": "Hi", "body": "Hello", "thread": "t1"},
    )
    assert made == "Made the draft with id d-new. It is not sent."
    (body,) = gmail.sent("POST", "drafts")
    assert body["message"]["threadId"] == "t1"
    changed = await mailbox.call(
        owner,
        chat,
        "change_gmail_draft",
        {"id": "d-new", "to": "ada@example.com", "subject": "Hi again", "body": "New"},
    )
    assert changed.startswith(WAITING)
    assert gmail.sent("PUT", "drafts/d-new") == []
    action_id = await last_action(app)
    assert await mailbox.decide(owner, action_id, True) == "done"
    (put,) = gmail.sent("PUT", "drafts/d-new")
    assert put["id"] == "d-new"


async def test_a_draft_without_a_thread_is_made_plain(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    chat = await new_conversation(app, owner)
    await mailbox.call(
        owner, chat, "make_gmail_draft", {"to": "ada@example.com", "subject": "Hi", "body": "Hey"}
    )
    (body,) = gmail.sent("POST", "drafts")
    assert "threadId" not in body["message"]


async def test_sending_a_draft_shows_it_and_sends_only_after_approval(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.draft("d1", "ada@example.com", "Invoice", "Please pay 500")
    chat = await new_conversation(app, owner)
    assert (await mailbox.call(owner, chat, "send_gmail_draft", {"id": "d1"})).startswith(WAITING)
    action = await actions(app)
    preview = action[-1].preview
    assert "To: ada@example.com" in preview and "Subject: Invoice" in preview
    assert "Please pay 500" in preview
    assert gmail.sent("POST", "drafts/send") == []
    status = await mailbox.decide(owner, action[-1].id, True)
    assert status == "done"
    assert gmail.sent("POST", "drafts/send") == [{"id": "d1"}]


async def test_a_draft_that_changed_after_it_was_shown_is_not_sent(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.draft("d1", "ada@example.com", "Invoice", "Please pay 500")
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "send_gmail_draft", {"id": "d1"})
    gmail.draft("d1", "eve@example.com", "Invoice", "Please pay 900")
    action_id = await last_action(app)
    assert await mailbox.decide(owner, action_id, True) == "failed"
    assert gmail.sent("POST", "drafts/send") == []
    (last,) = [row for row in await actions(app) if row.id == action_id]
    assert "changed since you were asked" in last.result


async def test_a_draft_that_is_not_there_is_refused_before_asking(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    chat = await new_conversation(app, owner)
    gmail.answers["drafts/"] = 404
    result = await mailbox.call(owner, chat, "send_gmail_draft", {"id": "gone"})
    assert result == "Refused. Google refused it, status 404."


async def test_labels_run_alone_on_a_clean_chat_and_can_be_undone(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t4"] = {"messages": []}
    gmail.labels["t4"] = {"INBOX", "UNREAD"}
    chat = await new_conversation(app, owner)
    result = await mailbox.call(
        owner, chat, "change_gmail_labels", {"thread": "t4", "remove": ["INBOX"]}
    )
    assert result == "Changed the labels."
    assert gmail.labels["t4"] == {"UNREAD"}
    action_id = await last_action(app)
    await mailbox.undo(owner, action_id)
    assert gmail.labels["t4"] == {"INBOX", "UNREAD"}
    assert gmail.sent("POST", "threads/t4/modify")[-1] == {
        "addLabelIds": ["INBOX"],
        "removeLabelIds": [],
    }


async def test_labels_ask_on_a_chat_with_others_text(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.labels["t5"] = set()
    chat = await new_conversation(app, owner, tainted=True)
    result = await mailbox.call(
        owner, chat, "change_gmail_labels", {"thread": "t5", "add": ["STARRED"]}
    )
    assert result.startswith(WAITING)
    assert gmail.labels["t5"] == set()


async def test_labels_that_changed_since_cannot_be_undone(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.labels["t6"] = {"INBOX"}
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "change_gmail_labels", {"thread": "t6", "remove": ["INBOX"]})
    action_id = await last_action(app)
    gmail.labels["t6"] = {"INBOX", "STARRED"}
    with pytest.raises(Exception, match="cannot be undone"):
        await mailbox.undo(owner, action_id)


async def test_an_undo_that_google_refuses_says_why(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.labels["t7"] = {"INBOX"}
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "change_gmail_labels", {"thread": "t7", "remove": ["INBOX"]})
    action_id = await last_action(app)
    gmail.answers["threads/t7"] = 403
    with pytest.raises(Exception, match="Google refused it, status 403."):
        await mailbox.undo(owner, action_id)


async def test_trashing_a_thread_shows_it_and_moves_it_after_approval(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t8"] = {"messages": [message("Promo", "Buy now")]}
    chat = await new_conversation(app, owner)
    result = await mailbox.call(owner, chat, "trash_gmail_thread", {"thread": "t8"})
    assert result.startswith(WAITING)
    action = (await actions(app))[-1]
    assert "Promo" in action.preview and "Move this mail thread" in action.preview
    assert "Messages: 1" in action.preview
    assert await mailbox.decide(owner, action.id, True) == "done"
    assert gmail.sent("POST", "threads/t8/trash") == [None]


async def test_a_thread_that_changed_before_the_bin_is_left_alone(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t9"] = {"messages": [message("Promo", "Buy now")]}
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "trash_gmail_thread", {"thread": "t9"})
    gmail.threads["t9"] = {"messages": [message("Bill", "Pay")]}
    action_id = await last_action(app)
    assert await mailbox.decide(owner, action_id, True) == "failed"
    assert gmail.sent("POST", "threads/t9/trash") == []


async def test_a_thread_that_gained_a_message_before_the_bin_is_left_alone(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    first = message("Promo", "Buy now")
    gmail.threads["t12"] = {"messages": [first]}
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "trash_gmail_thread", {"thread": "t12"})
    gmail.threads["t12"] = {"messages": [first, message("Promo", "Buy now")]}
    action_id = await last_action(app)
    assert await mailbox.decide(owner, action_id, True) == "failed"
    assert gmail.sent("POST", "threads/t12/trash") == []


async def test_a_write_that_fails_on_google_s_side_is_unknown(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.labels["t10"] = set()
    gmail.answers["threads/t10/modify"] = 500
    chat = await new_conversation(app, owner)
    result = await mailbox.call(
        owner, chat, "change_gmail_labels", {"thread": "t10", "add": ["Label_5"]}
    )
    assert "not known whether this happened" in result


async def test_gmail_is_refused_when_google_is_not_set_up(
    app: FastAPI, owner: UUID, outside: Outside, settings: Settings
) -> None:
    gate = Gate(app.state.sessions, settings, toolbox(), outside)
    chat = await new_conversation(app, owner)
    result = await gate.call(owner, chat, "search_gmail", {})
    assert "Google is not set up for the assistant." in result


async def test_gmail_s_own_labels_are_refused_except_the_four_that_may_change(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t5"] = {"messages": []}
    gmail.labels["t5"] = {"INBOX"}
    chat = await new_conversation(app, owner)
    refused = [
        {"add": ["TRASH"]},
        {"add": ["SPAM"]},
        {"remove": ["TRASH"]},
        {"add": ["CATEGORY_PROMOTIONS"]},
    ]
    for arguments in refused:
        result = await mailbox.call(
            owner, chat, "change_gmail_labels", {"thread": "t5", **arguments}
        )
        assert result.startswith("Refused.")
    assert gmail.sent("POST", "threads/t5/modify") == []
    allowed = {"add": ["STARRED", "UNREAD"], "remove": ["INBOX"]}
    result = await mailbox.call(owner, chat, "change_gmail_labels", {"thread": "t5", **allowed})
    assert result == "Changed the labels."
    assert gmail.labels["t5"] == {"STARRED", "UNREAD"}


async def test_labels_are_listed_by_id_and_name(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.label_list = [
        {"id": "INBOX", "name": "INBOX"},
        {"id": "Label_1", "name": "Work"},
    ]
    chat = await new_conversation(app, owner)
    result = await mailbox.call(owner, chat, "list_gmail_labels", {})
    assert result == "INBOX: INBOX\nLabel_1: Work"
    assert await mailbox.call(owner, chat, "list_gmail_labels", {"x": 1}) == (
        "Refused. x: Extra inputs are not permitted"
    )


async def test_a_draft_that_answers_a_thread_gets_its_reply_headers(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t2"] = {
        "messages": [
            threaded("Hi", "Old", {"Message-ID": "<m0@x.example>"}),
            threaded(
                "Re: Hi",
                "New",
                {"Message-ID": "<m1@x.example>", "References": "<m0@x.example>"},
            ),
        ]
    }
    chat = await new_conversation(app, owner)
    await mailbox.call(
        owner,
        chat,
        "make_gmail_draft",
        {"to": "ada@example.com", "subject": "Re: Hi", "body": "Yes", "thread": "t2"},
    )
    (body,) = gmail.sent("POST", "drafts")
    raw = decode(body["message"]["raw"])
    assert "In-Reply-To: <m1@x.example>" in raw
    assert "References: <m0@x.example> <m1@x.example>" in raw


async def test_changing_a_draft_keeps_its_thread_and_reply_headers(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    reply = [("In-Reply-To", "<m1@x.example>"), ("References", "<m1@x.example>")]
    headers = [("To", "ada@example.com"), ("Subject", "Hi"), *reply]
    gmail.drafts["d2"] = draft_with("d2", headers, "Hello", thread="t1")
    chat = await new_conversation(app, owner)
    changed = await mailbox.call(
        owner,
        chat,
        "change_gmail_draft",
        {"id": "d2", "to": "ada@example.com", "subject": "Hi", "body": "Hello again"},
    )
    assert changed == "Changed the draft. It is not sent."
    (put,) = gmail.sent("PUT", "drafts/d2")
    assert put["message"]["threadId"] == "t1"
    raw = decode(put["message"]["raw"])
    assert "In-Reply-To: <m1@x.example>" in raw and "Hello again" in raw


async def test_a_change_to_a_draft_can_be_undone(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.drafts["d5"] = draft_with("d5", [("To", "ada@example.com"), ("Subject", "Hi")], "Hey")
    chat = await new_conversation(app, owner)
    await mailbox.call(
        owner,
        chat,
        "change_gmail_draft",
        {"id": "d5", "to": "ada@example.com", "subject": "Hi again", "body": "New"},
    )
    await mailbox.undo(owner, await last_action(app))
    restored = decode(gmail.sent("PUT", "drafts/d5")[-1]["message"]["raw"])
    assert "Subject: Hi\n" in restored and "Hey" in restored


async def test_a_draft_changed_by_someone_else_cannot_have_its_change_undone(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.drafts["d6"] = draft_with("d6", [("To", "ada@example.com"), ("Subject", "Hi")], "Hey")
    chat = await new_conversation(app, owner)
    await mailbox.call(
        owner,
        chat,
        "change_gmail_draft",
        {"id": "d6", "to": "ada@example.com", "subject": "Hi again", "body": "New"},
    )
    gmail.drafts["d6"] = draft_with("d6", [("To", "eve@example.com"), ("Subject", "x")], "y")
    with pytest.raises(Refused, match="cannot be undone"):
        await mailbox.undo(owner, await last_action(app))


async def test_a_draft_with_copies_or_files_cannot_be_changed_here(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.drafts["d7"] = draft_with(
        "d7", [("To", "ada@example.com"), ("Cc", "eve@example.com")], "x"
    )
    chat = await new_conversation(app, owner)
    result = await mailbox.call(
        owner,
        chat,
        "change_gmail_draft",
        {"id": "d7", "to": "ada@example.com", "subject": "Hi", "body": "New"},
    )
    assert result.startswith("The draft has copies, files, an HTML part")
    assert gmail.sent("PUT", "drafts/d7") == []


def full_draft() -> dict[str, Any]:
    plain_and_html = {
        "mimeType": "multipart/alternative",
        "parts": [
            {"mimeType": "text/plain", "body": {"data": b64("Plain text")}},
            {"mimeType": "text/html", "body": {"data": b64("<p>Rich text</p>")}},
        ],
    }
    file = {
        "mimeType": "application/pdf",
        "filename": "invoice.pdf",
        "body": {"size": 2048, "attachmentId": "a1"},
    }
    headers = [
        {"name": "To", "value": "ada@example.com"},
        {"name": "Cc", "value": "eve@example.com"},
        {"name": "Bcc", "value": "hidden@example.com"},
        {"name": "Reply-To", "value": "desk@example.com"},
        {"name": "Subject", "value": "Invoice"},
    ]
    payload = {"mimeType": "multipart/mixed", "headers": headers, "parts": [plain_and_html, file]}
    return {"id": "m-d8", "threadId": "", "payload": payload}


async def test_sending_a_draft_shows_every_address_file_and_the_message_id(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.drafts["d8"] = full_draft()
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "send_gmail_draft", {"id": "d8"})
    preview = (await actions(app))[-1].preview
    for line in (
        "Cc: eve@example.com",
        "Bcc: hidden@example.com",
        "Reply-To: desk@example.com",
        "Attachment: invoice.pdf, 2048 bytes",
        "Message id: m-d8",
        "This draft also has an HTML part.",
        "Rich text",
    ):
        assert line in preview


async def test_a_draft_whose_message_id_changed_is_not_sent(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.drafts["d9"] = full_draft()
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "send_gmail_draft", {"id": "d9"})
    gmail.drafts["d9"]["id"] = "m-d9-edited"
    action_id = await last_action(app)
    assert await mailbox.decide(owner, action_id, True) == "failed"
    assert gmail.sent("POST", "drafts/send") == []


async def test_a_draft_part_that_is_not_text_or_a_file_is_not_sent(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    draft = full_draft()
    draft["payload"]["parts"].append({"mimeType": "image/png", "body": {"size": 9}})
    gmail.drafts["d10"] = draft
    chat = await new_conversation(app, owner)
    result = await mailbox.call(owner, chat, "send_gmail_draft", {"id": "d10"})
    assert result.startswith("Refused. The draft has a part that cannot be shown")


async def test_a_thread_without_a_message_id_gets_a_draft_without_reply_headers(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.threads["t3"] = {"messages": [message("Hi", "No id here")]}
    chat = await new_conversation(app, owner)
    await mailbox.call(
        owner,
        chat,
        "make_gmail_draft",
        {"to": "ada@example.com", "subject": "Re: Hi", "body": "Yes", "thread": "t3"},
    )
    (body,) = gmail.sent("POST", "drafts")
    assert "In-Reply-To" not in decode(body["message"]["raw"])
    assert body["message"]["threadId"] == "t3"


async def test_an_html_part_that_reads_the_same_as_the_plain_part_is_not_shown_twice(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    draft = full_draft()
    draft["payload"]["parts"][0]["parts"][1]["body"] = {"data": b64("<p>Plain text</p>")}
    gmail.drafts["d11"] = draft
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "send_gmail_draft", {"id": "d11"})
    preview = (await actions(app))[-1].preview
    assert "This draft also has an HTML part." in preview
    assert "which differs" not in preview


async def test_a_draft_that_gains_a_part_that_cannot_be_shown_is_not_sent(
    app: FastAPI, owner: UUID, mailbox: Gate, gmail: Gmail
) -> None:
    gmail.drafts["d12"] = full_draft()
    chat = await new_conversation(app, owner)
    await mailbox.call(owner, chat, "send_gmail_draft", {"id": "d12"})
    draft = full_draft()
    draft["payload"]["parts"].append({"mimeType": "image/png", "body": {"size": 9}})
    gmail.drafts["d12"] = draft
    action_id = await last_action(app)
    assert await mailbox.decide(owner, action_id, True) == "failed"
    assert gmail.sent("POST", "drafts/send") == []
    assert "cannot be shown" in (await actions(app))[-1].result
