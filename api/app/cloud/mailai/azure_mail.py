"""Sending email the way Azure Communication Services does, through the app's own mail sender.

A send is a long-running operation: the call answers 202 with an id, the mail goes out in the same
call, and the client reads the outcome by that id. The operation keeps its id, its time, how many
emails it made, and its outcome, never the text. The 24-hour quota counts the emails.

The sender must start with the key's mail prefix. Each `to` address is one email, because the app's
mail sender takes one recipient per email; copies (cc and bcc) are refused with a sentence.
"""

import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import formataddr, parseaddr
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.mailai import azure_common as common
from app.cloud.mailai.amazon_common import header_text, lock, refuse_keys, text_of, unknown_keys
from app.cloud.mailai.settings_azure import AzureMailaiSettings
from app.cloud.mailai.tables_azure import CloudMailOperation
from app.platforms import PlatformError
from app.platforms.email import Email, Sender

BAD = "BadRequest"
WINDOW = timedelta(hours=24)
AUDIENCE = "https://communication.azure.com/clients"
BODY_KEYS = frozenset(
    {
        "headers",
        "senderAddress",
        "content",
        "recipients",
        "attachments",
        "replyTo",
        "userEngagementTrackingDisabled",
    }
)
CONTENT_KEYS = frozenset({"subject", "plainText", "html"})
RECIPIENT_KEYS = frozenset({"to", "cc", "bcc"})
ADDRESS_KEYS = frozenset({"address", "displayName"})
HEADERS_SENT = {"in-reply-to": "in_reply_to", "references": "references"}
SWITCHED_OFF = "Sending email is switched off on this server."
NOT_SET = "Email is not set up on this server. Set EMAIL_PROVIDER."
NOT_YOURS = "This key may not send from that address. Make the key with --mail PREFIX."
NOT_ADDRESS = "The sender or a recipient is not an email address."
NO_REPLY_HEADERS = "This mail sender cannot send In-Reply-To or References headers."
REJECTED = "The mail sender did not accept the email. Try again later."
REJECTED_CODE = "SendFailed"
TAKEN = "This operation id is already used."
BAD_ID = "Operation-Id must be a UUID."
NOT_FOUND = "No operation has this id."
FAILED = "Failed"
SUCCEEDED = "Succeeded"


@dataclass(frozen=True)
class Parsed:
    """A send read and checked: one sender, one subject and text, one email per address."""

    sender: str
    subject: str
    text: str
    to: list[str]
    in_reply_to: str | None
    references: str | None


async def caller(call: Call) -> Caller:
    """Signed with a mail key's access key (HMAC), or a bearer token of the Microsoft login."""
    header = call.request.headers.get("authorization", "")
    if header.startswith("HMAC-SHA256 "):
        key = await common.hmac_key(call, header)
        return Caller(
            key_id=key.id,
            queue_prefix=None,
            group_prefix=None,
            cloud=common.KIND_MAIL,
            mail_prefix=key.mail_prefix,
        )
    if auth.bearer(call.request.headers) is not None:
        return await auth.azure_caller(call, AUDIENCE)
    raise Refused(
        "Unauthorized", "Sign with the access key (HMAC) or send a bearer token of Microsoft.", 401
    )


def bare_address(value: str) -> str:
    """The address inside `Name <address>`, refused when it is not one or holds a line break."""
    address = parseaddr(value)[1]
    if "@" not in address or any(ch in value for ch in "\r\n\x00"):
        raise Refused(BAD, NOT_ADDRESS, 400)
    return address


def _headers(raw: object) -> dict[str, str | None]:
    """The headers this server sends: In-Reply-To and References. Any other is refused."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise Refused(BAD, "headers must be an object of text values.", 400)
    found: dict[str, str | None] = {}
    for name, value in raw.items():
        field = HEADERS_SENT.get(name.casefold())
        if field is None:
            raise Refused(BAD, "Only the In-Reply-To and References headers are sent here.", 400)
        found[field] = header_text(value, name, BAD)
    return found


def _content(raw: object) -> tuple[str, str]:
    if not isinstance(raw, dict):
        raise Refused(BAD, "content must be an object.", 400)
    unknown_keys(raw, CONTENT_KEYS, BAD)
    if raw.get("html") is not None:
        raise Refused(BAD, "HTML is not sent by this server: send plainText.", 400)
    subject = header_text(raw.get("subject"), "subject", BAD)
    plain = raw.get("plainText", "")
    if not isinstance(plain, str) or "\x00" in plain:
        raise Refused(BAD, "plainText must be text.", 400)
    return subject, plain


def _recipient(raw: object) -> str:
    if not isinstance(raw, dict):
        raise Refused(BAD, "Each recipient must be an object with an address.", 400)
    unknown_keys(raw, ADDRESS_KEYS, BAD)
    address = bare_address(text_of(raw.get("address"), "address", BAD))
    display = raw.get("displayName")
    if display is None:
        return address
    return formataddr((header_text(display, "displayName", BAD), address))


_COPIES = "Copies (cc and bcc) are not sent by this server: send each address in to."


def _recipients(raw: object) -> list[str]:
    if not isinstance(raw, dict):
        raise Refused(BAD, "recipients must be an object with a to list.", 400)
    unknown_keys(raw, RECIPIENT_KEYS, BAD)
    refuse_keys(raw, {"cc": _COPIES, "bcc": _COPIES}, BAD)
    to = raw.get("to")
    if not isinstance(to, list) or not to:
        raise Refused(BAD, "recipients.to needs at least one address.", 400)
    return [_recipient(item) for item in to]


def parse(body: Mapping[str, Any]) -> Parsed:
    """The send, read and checked. Raises Refused with a sentence for what this server cannot do."""
    unknown_keys(body, BODY_KEYS, BAD)
    refuse_keys(
        body,
        {
            "attachments": "Attachments are not sent by this server.",
            "replyTo": "Reply-to addresses are not sent by this server.",
        },
        BAD,
    )
    tracking = body.get("userEngagementTrackingDisabled")
    if tracking is not None and not isinstance(tracking, bool):
        raise Refused(BAD, "userEngagementTrackingDisabled must be true or false.", 400)
    sender = bare_address(text_of(body.get("senderAddress"), "senderAddress", BAD))
    subject, text = _content(body.get("content"))
    headers = _headers(body.get("headers"))
    return Parsed(
        sender=sender,
        subject=subject,
        text=text,
        to=_recipients(body.get("recipients")),
        in_reply_to=headers.get("in_reply_to"),
        references=headers.get("references"),
    )


def operation_id_of(value: str | None) -> str | None:
    """The client's own operation id, when it sent one. It must be a UUID."""
    if value is None:
        return None
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise Refused(BAD, BAD_ID, 400) from None


async def emails_in_window(session: AsyncSession, key_id: str, now: datetime) -> int:
    """How many emails the key sent in the last 24 hours."""
    total = await session.scalar(
        select(func.coalesce(func.sum(CloudMailOperation.emails), 0)).where(
            CloudMailOperation.key_id == key_id,
            CloudMailOperation.created_at > now - WINDOW,
        )
    )
    return int(total or 0)


async def _send_all(mailer: Sender, parsed: Parsed) -> str | None:
    """Sends one email per address. Returns the error code when any email was not accepted."""
    failed = False
    for address in parsed.to:
        email = Email(
            sender=parsed.sender,
            to=address,
            subject=parsed.subject,
            text=parsed.text,
            in_reply_to=parsed.in_reply_to,
            references=parsed.references,
        )
        try:
            await mailer.send(email)
        except PlatformError:
            # Only the fact is kept: the platform's own words can quote the mail.
            failed = True
    return REJECTED_CODE if failed else None


async def create(
    call: Call,
    caller_: Caller,
    mailer: Sender | None,
    options: AzureMailaiSettings,
    body: Mapping[str, Any],
    operation_id: str | None,
) -> CloudMailOperation:
    """Checks the send, sends it, and records the operation. Every refusal comes before the send,
    so nothing is sent and nothing is counted for a refused call."""
    if not options.cloud_mailai_azure_mail_enabled:
        raise Refused("Forbidden", SWITCHED_OFF, 403)
    if mailer is None:
        raise Refused("ServiceUnavailable", NOT_SET, 503)
    parsed = parse(body)
    prefix = caller_.mail_prefix
    if prefix is None or not parsed.sender.casefold().startswith(prefix.casefold()):
        raise Refused("Forbidden", NOT_YOURS, 403)
    if (parsed.in_reply_to or parsed.references) and not getattr(mailer, "reply_headers", False):
        raise Refused(BAD, NO_REPLY_HEADERS, 400)
    op_id = operation_id or str(uuid.uuid4())
    await lock(call.session, caller_.key_id)
    if await call.session.get(CloudMailOperation, op_id) is not None:
        raise Refused("Conflict", TAKEN, 409)
    limit = options.cloud_mailai_azure_mail_a_day
    used = await emails_in_window(call.session, caller_.key_id, call.now)
    if used + len(parsed.to) > limit:
        sentence = f"The limit of {limit} emails in 24 hours is used up."
        raise Refused("TooManyRequests", sentence, 429)
    error_code = await _send_all(mailer, parsed)
    row = CloudMailOperation(
        id=op_id,
        key_id=caller_.key_id,
        created_at=call.now,
        emails=len(parsed.to),
        status=FAILED if error_code else SUCCEEDED,
        error_code=error_code,
    )
    call.session.add(row)
    return row


async def operation(call: Call, caller_: Caller, operation_id: str) -> CloudMailOperation:
    """The operation of this key. Another key's operation is not found, not refused."""
    row = await call.session.get(CloudMailOperation, operation_id)
    if row is None or row.key_id != caller_.key_id:
        raise Refused("NotFound", NOT_FOUND, 404)
    return row


def result_body(row: CloudMailOperation) -> dict[str, Any]:
    """Azure's EmailSendResult: the id, the status, and the error of a failed send."""
    body: dict[str, Any] = {"id": row.id, "status": row.status}
    if row.error_code is not None:
        body["error"] = {"code": row.error_code, "message": REJECTED}
    return body
