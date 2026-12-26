"""Reading received mail and sending mail. Mail is read with the standard library only."""

import json
import re
from datetime import datetime
from email import message_from_bytes, policy
from email.message import EmailMessage
from html.parser import HTMLParser
from typing import Annotated, Any
from uuid import UUID

from pydantic import AfterValidator, EmailStr, Field
from sqlalchemy import select

from app.assistant.arguments import Arguments, Body, ById, Line
from app.assistant.gate import Context, Done, Failed, Level, Tool
from app.assistant.text import clean, marked, visible
from app.models import MailMessage
from app.platforms import PlatformError
from app.platforms.email import Email

SEARCHED = 500
BODY_LIMIT = 6000
# These have no end tag, so they must not be counted as open.
VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
UNSEEN = {"script", "style", "head", "title", "template", "noscript"}
HIDING = re.compile(r"display\s*:\s*none|visibility\s*:\s*hidden|font-size\s*:\s*0(?![.\d])")


class _Text(HTMLParser):
    """The text a reader would see. Nothing is fetched and comments are dropped."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.open: list[tuple[str, bool]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in ("br", "p", "div", "tr", "li"):
            self.parts.append("\n")
        if tag in VOID:
            return
        found = dict(attrs)
        hidden = tag in UNSEEN or "hidden" in found or bool(HIDING.search(found.get("style") or ""))
        self.open.append((tag, hidden))

    def handle_endtag(self, tag: str) -> None:
        if tag in ("p", "div", "tr", "li"):
            self.parts.append("\n")
        for index in range(len(self.open) - 1, -1, -1):
            if self.open[index][0] == tag:
                del self.open[index:]
                return

    def handle_data(self, data: str) -> None:
        if not any(hidden for _, hidden in self.open):
            self.parts.append(data)


def html_text(html: str) -> str:
    parser = _Text()
    parser.feed(html)
    parser.close()
    return re.sub(r"\n\s*\n+", "\n\n", "".join(parser.parts)).strip()


def _parsed(raw: bytes) -> EmailMessage:
    return message_from_bytes(raw, policy=policy.default)


def body_text(raw: bytes) -> str:
    try:
        part = _parsed(raw).get_body(preferencelist=("plain", "html"))
        if part is None:
            return ""
        content = str(part.get_content())
        return clean(html_text(content) if part.get_content_type() == "text/html" else content)
    except Exception:  # A broken message must not stop the others from being read.
        return "This message could not be read."


def _header(raw: bytes, name: str) -> str:
    try:
        return clean(str(_parsed(raw)[name] or ""))
    except Exception:
        return ""


def _attachments(raw: bytes) -> list[str]:
    try:
        return [clean(part.get_filename() or "unnamed") for part in _parsed(raw).iter_attachments()]
    except Exception:
        return []


def message_ids(text: str) -> list[str]:
    """The <...> ids in a header. Only printable ASCII, so none can add a header of its own."""
    return re.findall(r"<[!-;=?-~]{1,250}>", text)


class Search(Arguments):
    query: str = Field(default="", max_length=200, description="Empty lists the newest mail.")
    limit: int = Field(default=10, ge=1, le=10)


def _plain(value: str) -> str:
    if not value.isascii():
        raise ValueError("the address must be plain ASCII")
    return value


class Send(Arguments):
    to: Annotated[EmailStr, AfterValidator(_plain)] = Field(description="One address.")
    subject: Line
    body: Body
    reply_to: UUID | None = Field(default=None, description="The id of the mail being answered.")


def _day(value: datetime) -> str:
    return value.isoformat(timespec="minutes")


async def search(context: Context, arguments: dict[str, Any]) -> Done:
    wanted = arguments["query"].lower()
    rows = await context.session.scalars(
        select(MailMessage).order_by(MailMessage.received_at.desc()).limit(SEARCHED)
    )
    found: list[dict[str, str]] = []
    for row in rows:
        text = body_text(row.raw)
        if wanted and wanted not in f"{row.sender}\n{row.subject}\n{text}".lower():
            continue
        found.append(
            {
                "id": str(row.id),
                "received": _day(row.received_at),
                "from": row.sender,
                "subject": row.subject,
                "start": text[:200],
            }
        )
        if len(found) == arguments["limit"]:
            break
    return Done(marked(found), tainted=bool(found))


async def read(context: Context, arguments: dict[str, Any]) -> Done:
    row = await context.session.get(MailMessage, UUID(arguments["id"]))
    if row is None:
        raise Failed("There is no mail with that id.")
    text = body_text(row.raw)
    data = {
        "id": str(row.id),
        "received": _day(row.received_at),
        "from": _header(row.raw, "From"),
        "reply_to": _header(row.raw, "Reply-To"),
        "to": _header(row.raw, "To"),
        "subject": _header(row.raw, "Subject"),
        "attachments": _attachments(row.raw),
        "text": text[:BODY_LIMIT],
        "cut": len(text) > BODY_LIMIT,
    }
    return Done(marked(data), tainted=True)


def _can_reply(context: Context) -> bool:
    return bool(getattr(context.email, "reply_headers", False))


async def prepare_send(context: Context, params: Send) -> dict[str, Any]:
    if context.email is None:
        raise Failed("Sending email is not set up.")
    stored: dict[str, Any] = {
        "sender": context.settings.email_from,
        "to": params.to,
        "subject": params.subject,
        "body": params.body,
        "in_reply_to": None,
        "references": None,
        "answering": None,
    }
    if params.reply_to:
        if not _can_reply(context):
            raise Failed(
                "The email platform in use cannot send replies. "
                "Send it without reply_to as a new email."
            )
        row = await context.session.get(MailMessage, params.reply_to)
        if row is None:
            raise Failed("There is no mail with that id.")
        own = message_ids(_header(row.raw, "Message-ID"))[:1]
        earlier = message_ids(_header(row.raw, "References") or _header(row.raw, "In-Reply-To"))
        if own:
            stored["in_reply_to"] = own[0]
            stored["references"] = " ".join((earlier + own)[-20:])
        stored["answering"] = row.sender
    return stored


def preview_send(stored: dict[str, Any]) -> str:
    lines = [
        "Send an email",
        f"From: {visible(stored['sender'])}",
        f"To: {visible(stored['to'])}",
        f"Subject: {visible(stored['subject'])}",
    ]
    if stored["answering"]:
        lines.append(f"A reply to mail from: {visible(json.dumps(stored['answering']))}")
    return "\n".join([*lines, "", visible(stored["body"])])


async def send(context: Context, arguments: dict[str, Any]) -> Done:
    if context.email is None or (arguments["in_reply_to"] and not _can_reply(context)):
        raise Failed("The email platform changed since you were asked. Nothing was sent.")
    email = Email(
        sender=arguments["sender"],
        to=arguments["to"],
        subject=arguments["subject"],
        text=arguments["body"],
        in_reply_to=arguments["in_reply_to"],
        references=arguments["references"],
    )
    try:
        await context.email.send(email)
    except PlatformError as error:
        # A refusal means it was not sent. Anything else may have arrived.
        if error.http_status and 400 <= error.http_status < 500:
            raise Failed(f"The email service refused it, status {error.http_status}.") from None
        raise
    return Done("The email was handed to the email service.")


TOOLS = [
    Tool(
        "search_mail",
        "Search mail",
        "Search received mail by sender, subject and text. Newest first.",
        Search,
        Level.READ,
        search,
    ),
    Tool("read_mail", "Read mail", "Read one received mail by its id.", ById, Level.READ, read),
    Tool(
        "send_email",
        "Send an email",
        "Write an email and ask the owner to approve sending it. To answer a mail, give reply_to.",
        Send,
        Level.ASK,
        send,
        prepare=prepare_send,
        preview=preview_send,
        outside=True,
    ),
]
