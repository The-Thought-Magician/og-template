"""Delivery status notices (RFC 3464): the message that tells a sender what happened to its mail.

A notice goes to the envelope sender of the failed message. A notice never gets a notice back,
because its own envelope sender is empty. The original message is included in full, or as its
headers only when the sender asked for RET=HDRS.
"""

import email.utils
import secrets
from datetime import datetime

ACTIONS = {"failed": "5.0.0", "delayed": "4.0.0", "delivered": "2.0.0"}


def _text(value: str) -> str:
    """Keep one line of text. Line breaks in a diagnostic would let it write new header lines."""
    return " ".join(value.replace("\r", " ").replace("\n", " ").split())[:500]


def build(
    *,
    action: str,
    hostname: str,
    recipient: str,
    sender: str,
    orcpt: str | None,
    diagnostic: str,
    original: bytes,
    ret: str | None,
    arrival: datetime,
    now: datetime,
) -> bytes:
    """Return the notice as bytes with CRLF line ends."""
    if action not in ACTIONS:
        raise ValueError("the notice action is not known")
    boundary = "dsn-" + secrets.token_hex(12)
    date = email.utils.format_datetime(now)
    status = ACTIONS[action]
    headers = original.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n" if ret == "HDRS" else original
    lines = [
        f"From: Mail Delivery System <mailer-daemon@{hostname}>",
        f"To: {_text(sender)}",
        f"Subject: Delivery status notification ({action})",
        f"Date: {date}",
        f"Message-ID: <{secrets.token_hex(16)}@{hostname}>",
        "Auto-Submitted: auto-replied",
        "MIME-Version: 1.0",
        f'Content-Type: multipart/report; report-type=delivery-status; boundary="{boundary}"',
        "",
        f"--{boundary}",
        "Content-Type: text/plain; charset=utf-8",
        "",
        f"Your message to {_text(recipient)} was {action}. Diagnostic: {_text(diagnostic)}",
        "",
        f"--{boundary}",
        "Content-Type: message/delivery-status",
        "",
        f"Reporting-MTA: dns; {hostname}",
        f"Arrival-Date: {email.utils.format_datetime(arrival)}",
        "",
        f"Final-Recipient: rfc822; {_text(recipient)}",
    ]
    if orcpt:
        lines.append(f"Original-Recipient: {_text(orcpt)}")
    lines += [
        f"Action: {action}",
        f"Status: {status}",
        f"Diagnostic-Code: smtp; {_text(diagnostic)}",
        "",
        f"--{boundary}",
        "Content-Type: message/rfc822" if ret != "HDRS" else "Content-Type: text/rfc822-headers",
        "",
    ]
    head = "\r\n".join(lines).encode("utf-8") + b"\r\n"
    tail = f"\r\n--{boundary}--\r\n".encode("ascii")
    return head + headers + tail
