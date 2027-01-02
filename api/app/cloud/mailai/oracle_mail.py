"""SubmitEmail of the Oracle Email Data Plane: one email through the app's own mail sender.

The body is checked field by field. A field the app's mail sender cannot carry (a second To
address, Cc, Bcc, an HTML body, Reply-To, custom headers, or a messageId) is refused with a
sentence, never sent without it. The From address must start with the key's `--mail PREFIX`.
The server keeps the id and time of each email, not its text, for the 24-hour quota.
"""

import re
from dataclasses import dataclass
from email.utils import formataddr
from typing import Any
from uuid import uuid4

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.mailai import amazon_common as common
from app.cloud.mailai import amazon_mail
from app.cloud.mailai.oracle_values import INVALID
from app.cloud.mailai.settings_oracle import OracleMailaiSettings
from app.cloud.mailai.tables_amazon import CloudMailSent
from app.platforms import PlatformError
from app.platforms.email import Email, Sender

OFF = "Sending email is switched off on this server. Set CLOUD_MAILAI_ORACLE_SEND_ENABLED=true."
NO_SENDER = "The app has no mail sender set, so no email is sent. Set EMAIL_PROVIDER."
NOT_YOURS = "This key may not send from that address. Make the key with --mail PREFIX."
REJECTED = "The mail sender did not accept the email. Try again later."
# An OCID as Oracle writes it: ocid1.<resource type>.<realm>.<region or empty>.<unique part>.
OCID = re.compile(r"ocid1\.[a-z]+\.[a-z0-9]+\..+")
KNOWN = ("messageId", "sender", "recipients", "subject", "bodyHtml", "bodyText", "replyTo")
KNOWN_FIELDS = (*KNOWN, "headerFields")
NOT_CARRIED = {
    "messageId": "A messageId is not carried: this server does not set the Message-ID header.",
    "bodyHtml": "An HTML body is not carried: this server's mail sender sends bodyText only.",
    "replyTo": "replyTo is not carried by this server's mail sender.",
    "headerFields": "headerFields are not carried by this server's mail sender.",
}
NOT_CARRIED_RECIPIENTS = {
    "cc": "cc is not carried: this server's mail sender takes one To address.",
    "bcc": "bcc is not carried: this server's mail sender takes one To address.",
}


@dataclass(frozen=True)
class Mail:
    # The From header, as "Name <address>" when a name was given.
    sender: str
    # The bare From address, which the key's prefix is checked against.
    address: str
    # The To header, as "Name <address>" when a name was given.
    to: str
    subject: str
    text: str


def _object(value: object, name: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not value:
        raise Refused(INVALID, f"{name} is required.", 400)
    return value


def _address(value: object, name: str) -> tuple[str, str]:
    """An EmailAddress object, as (address, display name). The address must be a plain address,
    so that no header text can be carried in it."""
    if not isinstance(value, dict):
        raise Refused(INVALID, f"{name} is not an email address object.", 400)
    common.unknown_keys(value, ("email", "name"), INVALID)
    address = common.text_of(value.get("email"), f"{name}.email", INVALID)
    display = value.get("name") or ""
    if not isinstance(display, str) or any(ch in display for ch in "\x00\r\n"):
        raise Refused(INVALID, f"{name}.name is not text this server can store.", 400)
    if amazon_mail.bare_address(address, INVALID) != address or any(
        ch.isspace() or ch in '<>,;"\\' for ch in address
    ):
        raise Refused(INVALID, f"{name}.email is not a plain email address.", 400)
    return address, display


def parse(body: dict[str, Any]) -> Mail:
    """The body of a SubmitEmail call as one email. Refuses what the mail sender cannot carry."""
    common.refuse_keys(body, NOT_CARRIED, INVALID)
    common.unknown_keys(body, KNOWN_FIELDS, INVALID)
    sender = _object(body.get("sender"), "sender")
    common.unknown_keys(sender, ("senderAddress", "compartmentId"), INVALID)
    address, display = _address(sender.get("senderAddress"), "sender.senderAddress")
    compartment = common.text_of(sender.get("compartmentId"), "sender.compartmentId", INVALID)
    if OCID.fullmatch(compartment) is None:
        raise Refused(INVALID, "sender.compartmentId is not an OCID.", 400)
    recipients = _object(body.get("recipients"), "recipients")
    common.unknown_keys(recipients, ("to", "cc", "bcc"), INVALID)
    common.refuse_keys(recipients, NOT_CARRIED_RECIPIENTS, INVALID)
    to_list = recipients.get("to")
    if not isinstance(to_list, list) or len(to_list) != 1:
        raise Refused(INVALID, "Exactly one To address is carried by this server.", 400)
    to_address, to_name = _address(to_list[0], "recipients.to[0]")
    return Mail(
        sender=formataddr((display, address)),
        address=address,
        to=formataddr((to_name, to_address)),
        subject=common.header_text(body.get("subject"), "subject", INVALID),
        text=common.text_of(body.get("bodyText"), "bodyText", INVALID),
    )


async def send(
    call: Call,
    caller: Caller,
    mailer: Sender | None,
    options: OracleMailaiSettings,
    body: dict[str, Any],
) -> dict[str, Any]:
    """Sends the email and records it. Returns the SubmitEmail answer. A refusal before the send
    leaves nothing sent and nothing counted. The answer's ids are the server's own record ids:
    the header of the email does not carry messageId (see NOT_CARRIED)."""
    if mailer is None:
        raise Refused("ServiceUnavailable", NO_SENDER, 503)
    mail = parse(body)
    prefix = caller.mail_prefix
    if prefix is None or not mail.address.casefold().startswith(prefix.casefold()):
        raise Refused("NotAuthorizedOrNotFound", NOT_YOURS, 403)
    await common.lock(call.session, caller.key_id)
    limit = options.cloud_mailai_oracle_send_a_day
    if await amazon_mail.sent_in_window(call.session, caller.key_id, call.now) >= limit:
        raise Refused(
            "LimitExceeded",
            f"The limit of {limit} emails in 24 hours is used up.",
            400,
        )
    try:
        email = Email(sender=mail.sender, to=mail.to, subject=mail.subject, text=mail.text)
        await mailer.send(email)
    except PlatformError:
        # Only the platform's name and code are known here; they are not shown.
        raise Refused("ServiceUnavailable", REJECTED, 503) from None
    record = str(uuid4())
    call.session.add(CloudMailSent(key_id=caller.key_id, sent_at=call.now, message_id=record))
    # No suppression list is kept here, so no address is reported as suppressed.
    return {"messageId": record, "envelopeId": str(uuid4()), "suppressedRecipients": []}
