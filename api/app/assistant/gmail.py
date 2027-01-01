"""Gmail for the assistant, through `google_api.py`.

Reading marks the chat as holding text from others. Making and changing drafts and labels run
alone unless the chat has read such text. Sending a draft and moving a thread to the bin always
ask, and what is shown is what is done: a draft that changed since is not sent.
"""

import base64
import hashlib
import json
import re
from collections.abc import Iterator
from email.message import EmailMessage
from typing import Annotated, Any

from pydantic import AfterValidator, EmailStr, Field, StringConstraints

from app.assistant.arguments import Arguments, Body, Line
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.google_api import Google
from app.assistant.inbox import html_text, plain
from app.assistant.text import marked, visible
from app.assistant.undo import thread_labels

READ_LIMIT = 20_000
Id = Annotated[str, StringConstraints(pattern=r"^[0-9A-Za-z_-]{1,64}$")]
SYSTEM_LABEL = re.compile(r"[A-Z_]+")
# Gmail's own labels bin mail or mark it read for others, so only these four may change.
SHOWN_SYSTEM_LABELS = frozenset({"INBOX", "STARRED", "IMPORTANT", "UNREAD"})


def _allowed_label(label: str) -> str:
    if SYSTEM_LABEL.fullmatch(label) and label not in SHOWN_SYSTEM_LABELS:
        raise ValueError(f"{label} cannot be changed here.")
    return label


Label = Annotated[
    str,
    StringConstraints(pattern=r"^[0-9A-Za-z_-]{1,100}$"),
    AfterValidator(_allowed_label),
]
Address = Annotated[EmailStr, AfterValidator(plain)]
NOT_SET_UP = "Google is not set up for the assistant."
CHANGED = "The draft changed since you were asked. Nothing was sent."
MOVED_CHANGED = "The mail changed since you were asked. Nothing was moved."


class Search(Arguments):
    query: str = Field(default="", max_length=200, description="Words as in Gmail's search box.")
    limit: int = Field(default=5, ge=1, le=10)


class ThreadId(Arguments):
    thread: Id


class DraftFields(Arguments):
    to: Address = Field(description="One address.")
    subject: Line
    body: Body


class NewDraft(DraftFields):
    thread: Id | None = Field(default=None, description="The thread this answers, if any.")


class ChangeDraft(DraftFields):
    id: Id


class SendDraft(Arguments):
    id: Id


class NoInput(Arguments):
    """The tool takes no arguments."""


class Labels(Arguments):
    thread: Id
    add: list[Label] = Field(default_factory=list, max_length=10)
    remove: list[Label] = Field(default_factory=list, max_length=10)


def _google(context: Context) -> Google:
    if context.google is None:
        raise Failed(NOT_SET_UP)
    return context.google


def _raw(to: str, subject: str, body: str) -> str:
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def _headers(payload: dict[str, Any]) -> dict[str, str]:
    return {item["name"].lower(): item["value"] for item in payload.get("headers", [])}


def _leaves(part: dict[str, Any]) -> Iterator[dict[str, Any]]:
    children = part.get("parts")
    if children:
        for child in children:
            yield from _leaves(child)
    else:
        yield part


def _decoded(part: dict[str, Any]) -> str:
    data = part.get("body", {}).get("data", "")
    if not data:
        return ""
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _text(payload: dict[str, Any]) -> str:
    """The plain text of a message, or its HTML read as text when it has no plain part."""
    leaves = [part for part in _leaves(payload) if not part.get("filename")]
    plain_parts = [part for part in leaves if part.get("mimeType") == "text/plain"]
    if plain_parts:
        return "".join(_decoded(part) for part in plain_parts)
    html = [part for part in leaves if part.get("mimeType") == "text/html"]
    return html_text("".join(_decoded(part) for part in html))


def _message(message: dict[str, Any]) -> dict[str, Any]:
    payload = message.get("payload", {})
    headers = _headers(payload)
    return {
        "from": headers.get("from", ""),
        "to": headers.get("to", ""),
        "date": headers.get("date", ""),
        "subject": headers.get("subject", ""),
        "text": _text(payload),
        "attachments": [part["filename"] for part in _leaves(payload) if part.get("filename")],
    }


def _within(messages: list[dict[str, Any]], limit: int) -> tuple[list[dict[str, Any]], bool]:
    """Keeps the first `limit` characters of the text of all the messages, in order."""
    kept: list[dict[str, Any]] = []
    left = limit
    cut = False
    for message in messages:
        text = message["text"]
        cut = cut or len(text) > left
        kept.append({**message, "text": text[:left]})
        left -= min(len(text), left)
    return kept, cut


async def search(context: Context, arguments: dict[str, Any]) -> Done:
    params = Search.model_validate(arguments)
    reply = await _google(context).call(
        context.session,
        context.owner,
        "mail",
        "GET",
        "threads",
        params={"q": params.query, "maxResults": str(params.limit)},
    )
    found = [
        {"id": thread["id"], "snippet": thread.get("snippet", "")}
        for thread in (reply or {}).get("threads", [])
    ]
    return Done(marked(found), tainted=bool(found))


async def read(context: Context, arguments: dict[str, Any]) -> Done:
    params = ThreadId.model_validate(arguments)
    reply = await _google(context).call(
        context.session,
        context.owner,
        "mail",
        "GET",
        f"threads/{params.thread}",
        params={"format": "full"},
    )
    messages = [_message(message) for message in (reply or {}).get("messages", [])]
    kept, cut = _within(messages, READ_LIMIT)
    # The text is kept to READ_LIMIT; the rest of the answer around it needs the room.
    return Done(marked({"messages": kept, "cut": cut}), tainted=True, limit=2 * READ_LIMIT)


async def make_draft(context: Context, arguments: dict[str, Any]) -> Done:
    params = NewDraft.model_validate(arguments)
    message: dict[str, Any] = {"raw": _raw(params.to, params.subject, params.body)}
    if params.thread:
        message["threadId"] = params.thread
    reply = await _google(context).call(
        context.session, context.owner, "mail", "POST", "drafts", json={"message": message}
    )
    return Done(f"Made the draft with id {(reply or {})['id']}. It is not sent.")


async def change_draft(context: Context, arguments: dict[str, Any]) -> Done:
    params = ChangeDraft.model_validate(arguments)
    raw = _raw(params.to, params.subject, params.body)
    await _google(context).call(
        context.session,
        context.owner,
        "mail",
        "PUT",
        f"drafts/{params.id}",
        json={"id": params.id, "message": {"raw": raw}},
    )
    return Done("Changed the draft. It is not sent.")


async def _draft(context: Context, draft: str) -> dict[str, str]:
    reply = await _google(context).call(
        context.session,
        context.owner,
        "mail",
        "GET",
        f"drafts/{draft}",
        params={"format": "full"},
    )
    payload = (reply or {}).get("message", {}).get("payload", {})
    headers = _headers(payload)
    return {
        "id": draft,
        "to": headers.get("to", ""),
        "subject": headers.get("subject", ""),
        "body": _text(payload),
    }


def _digest(draft: dict[str, str]) -> str:
    fields = [draft["to"], draft["subject"], draft["body"]]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


async def prepare_send(context: Context, params: SendDraft) -> dict[str, Any]:
    draft = await _draft(context, params.id)
    return {**draft, "digest": _digest(draft)}


def preview_send(stored: dict[str, Any]) -> str:
    lines = [
        "Send this email",
        f"To: {visible(stored['to'])}",
        f"Subject: {visible(stored['subject'])}",
    ]
    return "\n".join([*lines, "", visible(stored["body"])])


async def send_draft(context: Context, arguments: dict[str, Any]) -> Done:
    draft = await _draft(context, arguments["id"])
    if _digest(draft) != arguments["digest"]:
        raise Failed(CHANGED)
    await _google(context).call(
        context.session,
        context.owner,
        "mail",
        "POST",
        "drafts/send",
        json={"id": arguments["id"]},
    )
    return Done("The email was sent.")


async def _head(context: Context, thread: str) -> str:
    reply = await _google(context).call(
        context.session,
        context.owner,
        "mail",
        "GET",
        f"threads/{thread}",
        params={"format": "metadata"},
    )
    messages = (reply or {}).get("messages", [])
    headers = _headers(messages[0].get("payload", {})) if messages else {}
    shown = f"From: {headers.get('from', '')}\nSubject: {headers.get('subject', '')}"
    return f"{shown}\nMessages: {len(messages)}"


async def prepare_trash(context: Context, params: ThreadId) -> dict[str, Any]:
    return {"thread": params.thread, "head": await _head(context, params.thread)}


def preview_trash(stored: dict[str, Any]) -> str:
    return f"Move this mail thread to the bin\n{visible(stored['head'])}"


async def trash(context: Context, arguments: dict[str, Any]) -> Done:
    if await _head(context, arguments["thread"]) != arguments["head"]:
        raise Failed(MOVED_CHANGED)
    await _google(context).call(
        context.session, context.owner, "mail", "POST", f"threads/{arguments['thread']}/trash"
    )
    return Done("Moved the thread to the bin.")


async def list_labels(context: Context, arguments: dict[str, Any]) -> Done:
    NoInput.model_validate(arguments)
    reply = await _google(context).call(context.session, context.owner, "mail", "GET", "labels")
    lines = [f"{label['id']}: {label['name']}" for label in (reply or {}).get("labels", [])]
    return Done("\n".join(lines) or "There are no labels.")


async def change_labels(context: Context, arguments: dict[str, Any]) -> Done:
    params = Labels.model_validate(arguments)
    google = _google(context)
    shown = await google.call(
        context.session,
        context.owner,
        "mail",
        "GET",
        f"threads/{params.thread}",
        params={"format": "minimal"},
    )
    before = thread_labels(shown or {})
    after = (before | set(params.add)) - set(params.remove)
    await google.call(
        context.session,
        context.owner,
        "mail",
        "POST",
        f"threads/{params.thread}/modify",
        json={"addLabelIds": params.add, "removeLabelIds": params.remove},
    )
    undo = {
        "kind": "mail_labels",
        "thread": params.thread,
        "before": sorted(before),
        "after": sorted(after),
    }
    return Done("Changed the labels.", undo=undo)


TOOLS = [
    Tool(
        "search_gmail",
        "Search Gmail",
        "Search the owner's Gmail threads. Returns ids and short snippets, newest first.",
        Search,
        Level.READ,
        search,
    ),
    Tool(
        "read_gmail_thread",
        "Read a Gmail thread",
        "Read the text of a Gmail thread by id. Attachments are listed by name only.",
        ThreadId,
        Level.READ,
        read,
    ),
    Tool(
        "make_gmail_draft",
        "Make a Gmail draft",
        "Save a new draft in Gmail. It is not sent. Give thread to answer a thread.",
        NewDraft,
        Level.SMALL,
        make_draft,
        asks_when_tainted=False,
        outside=True,
    ),
    Tool(
        "change_gmail_draft",
        "Change a Gmail draft",
        "Replace the address, subject and text of a draft. It is not sent.",
        ChangeDraft,
        Level.SMALL,
        change_draft,
        asks_when_tainted=False,
        outside=True,
    ),
    Tool(
        "send_gmail_draft",
        "Send a Gmail draft",
        "Send a draft. The owner is asked first and sees its exact address, subject and text.",
        SendDraft,
        Level.ASK,
        send_draft,
        prepare=prepare_send,
        preview=preview_send,
        outside=True,
    ),
    Tool(
        "list_gmail_labels",
        "List Gmail labels",
        "List the owner's Gmail labels, each by id and name.",
        NoInput,
        Level.READ,
        list_labels,
    ),
    Tool(
        "change_gmail_labels",
        "Change Gmail labels",
        "Add or remove labels on a thread. To archive, remove INBOX. Can be undone.",
        Labels,
        Level.SMALL,
        change_labels,
        asks_when_tainted=True,
        outside=True,
    ),
    Tool(
        "trash_gmail_thread",
        "Move a Gmail thread to the bin",
        "Move a thread to the bin. The owner is asked first. Nothing is deleted for good.",
        ThreadId,
        Level.ASK,
        trash,
        prepare=prepare_trash,
        preview=preview_trash,
        outside=True,
    ),
]
