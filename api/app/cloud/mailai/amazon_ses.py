"""Amazon SES v2 (REST JSON): SendEmail and GetAccount. Every other call is refused in one sentence.

SendEmail sends one plain text email through the app's mail sender. Its fields that the mail
sender cannot carry (copies, HTML, raw MIME, templates, reply-to, tags) are refused by name.
"""

import json
from typing import Any

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.mailai import amazon_common, amazon_mail, amazon_refused
from app.platforms.email import Email

SEND_PATH = "/v2/email/outbound-emails"
ACCOUNT_PATH = "/v2/email/account"
BULK_PATH = "/v2/email/outbound-bulk-emails"
BAD = "BadRequestException"
COPY_KEYS = ("CcAddresses", "BccAddresses")
DESTINATION_KEYS = ("ToAddresses", *COPY_KEYS)
CONTENT_KEYS = ("Simple", "Raw", "Template")
SIMPLE_SENTENCES = {
    "Headers": "Custom headers are not sent here.",
    "Attachments": amazon_refused.RAW,
}
MAX_RATE = 1.0  # A figure for clients, as SES reports it. The mail sender is not rate limited here.


async def answer(call: Call) -> Response:
    caller = await auth.amazon_caller(call, "ses")
    request = call.request
    if request.method == "POST" and request.raw_path == SEND_PATH:
        body = amazon_common.json_body(call, BAD)
        email = email_of(body)
        message_id = await amazon_mail.send(call, caller, email, BAD)
        return _ok({"MessageId": message_id}, request.request_id)
    if request.method == "GET" and request.raw_path == ACCOUNT_PATH:
        sent = await amazon_mail.sent_in_window(call.session, caller.key_id, call.now)
        account = {
            "SendingEnabled": sending_enabled(call),
            "SendQuota": {
                "Max24HourSend": float(call.settings.mailai.cloud_mail_a_day),
                "MaxSendRate": MAX_RATE,
                "SentLast24Hours": float(sent),
            },
        }
        return _ok(account, request.request_id)
    if request.raw_path == BULK_PATH:
        raise Refused(BAD, amazon_refused.BULK, 400)
    raise amazon_refused.ses_v2_route()


def sending_enabled(call: Call) -> bool:
    """Whether this server sends mail: the switch is on and the app has a mail sender."""
    return call.settings.mailai.cloud_mail_send and call.mailer is not None


def email_of(body: dict[str, Any]) -> Email:
    """The one email a SendEmail body asks for. Anything the mail sender cannot carry is refused."""
    amazon_common.refuse_keys(body, amazon_refused.SES_V2_FIELDS, BAD)
    amazon_common.unknown_keys(
        body,
        ("FromEmailAddress", "Destination", "Content", *amazon_refused.SES_V2_FIELDS),
        BAD,
    )
    sender = amazon_common.text_of(body.get("FromEmailAddress"), "FromEmailAddress", BAD)
    to = _one_recipient(body.get("Destination"))
    text, subject = _simple_content(body.get("Content"))
    return Email(sender=sender, to=to, subject=subject, text=text)


def _one_recipient(destination: object) -> str:
    if not isinstance(destination, dict):
        raise Refused(BAD, "Destination is required.", 400)
    amazon_common.unknown_keys(destination, DESTINATION_KEYS, BAD)
    if any(destination.get(key) for key in COPY_KEYS):
        raise Refused(BAD, amazon_refused.COPIES, 400)
    to = destination.get("ToAddresses")
    if not isinstance(to, list) or not to:
        raise Refused(BAD, "ToAddresses is required.", 400)
    if len(to) != 1:
        raise Refused(BAD, amazon_refused.MANY, 400)
    return amazon_common.text_of(to[0], "ToAddresses", BAD)


def _simple_content(content: object) -> tuple[str, str]:
    """The subject and the text of Simple content."""
    if not isinstance(content, dict):
        raise Refused(BAD, "Content is required.", 400)
    if content.get("Raw"):
        raise Refused(BAD, amazon_refused.RAW, 400)
    if content.get("Template"):
        raise Refused(BAD, amazon_refused.TEMPLATE, 400)
    simple = content.get("Simple")
    if not isinstance(simple, dict) or set(content) - set(CONTENT_KEYS):
        raise Refused(BAD, "Content must be Simple content.", 400)
    amazon_common.refuse_keys(simple, SIMPLE_SENTENCES, BAD)
    amazon_common.unknown_keys(simple, ("Subject", "Body"), BAD)
    subject = _part(simple.get("Subject"), "Subject", header=True)
    body = simple.get("Body")
    if not isinstance(body, dict) or set(body) - {"Text"}:
        raise Refused(BAD, amazon_refused.HTML, 400)
    text = _part(body.get("Text"), "Text")
    return text, subject


def _part(part: object, name: str, *, header: bool = False) -> str:
    """One text part: its data, in UTF-8 only. A header part (the subject) has no line break."""
    if not isinstance(part, dict):
        raise Refused(BAD, f"{name} is required.", 400)
    charset = part.get("Charset")
    if charset not in (None, "", "UTF-8"):
        raise Refused(BAD, amazon_refused.CHARSET, 400)
    read = amazon_common.header_text if header else amazon_common.text_of
    return read(part.get("Data"), f"{name}.Data", BAD)


def _ok(body: dict[str, Any], request_id: str) -> Response:
    return Response(
        json.dumps(body),
        200,
        headers={"x-amzn-requestid": request_id},
        media_type=amazon_common.JSON_TYPE,
    )
