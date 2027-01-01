"""Gmail messages and drafts, read and written for the assistant.

It imports nothing from the rest of the assistant, so the undo of a draft can use it too.
"""

import base64
import hashlib
import json
from collections.abc import Iterator
from email.message import EmailMessage
from typing import Any

REPLY_HEADERS = ("In-Reply-To", "References")


def raw(to: str, subject: str, body: str, reply: dict[str, str]) -> str:
    message = EmailMessage()
    message["To"] = to
    message["Subject"] = subject
    for name, value in reply.items():
        message[name] = value
    message.set_content(body)
    return base64.urlsafe_b64encode(message.as_bytes()).decode()


def as_text(value: str) -> str:
    """Gmail keeps line ends as CRLF and may add one at the end; the owner sees plain lines."""
    return value.replace("\r\n", "\n").rstrip("\n")


def headers(payload: dict[str, Any]) -> dict[str, str]:
    return {item["name"].lower(): item["value"] for item in payload.get("headers", [])}


def leaves(part: dict[str, Any]) -> Iterator[dict[str, Any]]:
    children = part.get("parts")
    if children:
        for child in children:
            yield from leaves(child)
    else:
        yield part


def decoded(part: dict[str, Any]) -> str:
    data = part.get("body", {}).get("data", "")
    if not data:
        return ""
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def draft_of(reply: dict[str, Any]) -> dict[str, Any]:
    """What a draft holds. `unseen` is True when it has a part that is neither text nor a file,
    which the owner could not be shown."""
    message = reply.get("message", {})
    payload = message.get("payload", {})
    found = headers(payload)
    parts = list(leaves(payload))
    files = [part for part in parts if part.get("filename")]
    bodies = [part for part in parts if not part.get("filename")]
    plain = [part for part in bodies if part.get("mimeType") == "text/plain"]
    html = [part for part in bodies if part.get("mimeType") == "text/html"]
    return {
        "message_id": message.get("id", ""),
        "thread": message.get("threadId", ""),
        "to": found.get("to", ""),
        "cc": found.get("cc", ""),
        "bcc": found.get("bcc", ""),
        "reply_to": found.get("reply-to", ""),
        "subject": found.get("subject", ""),
        "body": as_text("".join(decoded(part) for part in plain)),
        "html": "".join(decoded(part) for part in html),
        "has_html": bool(html),
        "attachments": [
            {"name": part["filename"], "size": part.get("body", {}).get("size", 0)}
            for part in files
        ],
        "reply": {name: found[name.lower()] for name in REPLY_HEADERS if name.lower() in found},
        "unseen": len(plain) + len(html) + len(files) != len(parts),
    }


def draft_update(
    draft_id: str, thread: str, to: str, subject: str, body: str, reply: dict[str, str]
) -> dict[str, Any]:
    """The body of a draft update. The thread is kept, and so are the reply headers."""
    message: dict[str, Any] = {"raw": raw(to, subject, body, reply)}
    if thread:
        message["threadId"] = thread
    return {"id": draft_id, "message": message}


def digest(draft: dict[str, Any]) -> str:
    """Changes with every field of the draft, and the message id that Gmail changes on each edit."""
    return hashlib.sha256(
        json.dumps(draft, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
