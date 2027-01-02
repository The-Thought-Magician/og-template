"""Amazon SES v1 (query form, XML): SendEmail, GetSendQuota and GetAccountSendingEnabled.

The form is read with the same decoder as SNS's. Other actions are refused by name, or as one
sentence when they are not served here.
"""

from typing import Any
from xml.sax.saxutils import escape

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.mailai import amazon_common, amazon_mail, amazon_refused
from app.cloud.mailai.amazon_ses import sending_enabled
from app.cloud.topics import amazon_form
from app.platforms.email import Email

NS = "http://ses.amazonaws.com/doc/2010-12-01/"
CODE = "InvalidParameterValue"
MAX_RATE = 1.0  # A figure for clients, as SES reports it. The mail sender is not rate limited here.


async def answer(call: Call) -> Response:
    caller = await auth.amazon_caller(call, "ses")
    action, params = amazon_form.decode(call.request.body.decode("latin-1"))
    refusal = amazon_refused.ses_v1_action(action)
    if refusal is not None:
        raise refusal
    if action == "SendEmail":
        email = email_of(params)
        message_id = await amazon_mail.send(call, caller, email, CODE)
        result = f"<MessageId>{escape(message_id)}</MessageId>"
    elif action == "GetSendQuota":
        sent = await amazon_mail.sent_in_window(call.session, caller.key_id, call.now)
        quota = call.settings.mailai.cloud_mail_a_day
        result = (
            f"<Max24HourSend>{float(quota)}</Max24HourSend>"
            f"<MaxSendRate>{MAX_RATE}</MaxSendRate>"
            f"<SentLast24Hours>{float(sent)}</SentLast24Hours>"
        )
    elif action == "GetAccountSendingEnabled":
        enabled = "true" if sending_enabled(call) else "false"
        result = f"<Enabled>{enabled}</Enabled>"
    else:
        raise amazon_refused.ses_v1_unknown()
    return Response(_xml(action, result, call.request.request_id), media_type="text/xml")


def email_of(params: dict[str, Any]) -> Email:
    """The one email a SendEmail form asks for. Anything the mail sender cannot carry is refused."""
    refused = [name for name in amazon_refused.SES_V1_FIELDS if params.get(name)]
    if refused:
        raise Refused("InvalidParameterValue", amazon_refused.SES_V1_FIELDS[refused[0]], 400)
    amazon_common.unknown_keys(
        params,
        ("Source", "Destination", "Message", *amazon_refused.SES_V1_FIELDS),
        CODE,
    )
    sender = amazon_common.text_of(params.get("Source"), "Source", CODE)
    to = _one_recipient(params.get("Destination"))
    subject, text = _message(params.get("Message"))
    return Email(sender=sender, to=to, subject=subject, text=text)


def _one_recipient(destination: object) -> str:
    if not isinstance(destination, dict):
        raise Refused(CODE, "Destination is required.", 400)
    amazon_common.unknown_keys(destination, ("ToAddresses", "CcAddresses", "BccAddresses"), CODE)
    if destination.get("CcAddresses") or destination.get("BccAddresses"):
        raise Refused(CODE, amazon_refused.COPIES, 400)
    to = destination.get("ToAddresses")
    if not isinstance(to, list) or not to:
        raise Refused(CODE, "ToAddresses is required.", 400)
    if len(to) != 1:
        raise Refused(CODE, amazon_refused.MANY, 400)
    return amazon_common.text_of(to[0], "ToAddresses", CODE)


def _message(message: object) -> tuple[str, str]:
    """The subject and the text of a Message. HTML is refused."""
    if not isinstance(message, dict):
        raise Refused(CODE, "Message is required.", 400)
    amazon_common.unknown_keys(message, ("Subject", "Body"), CODE)
    body = message.get("Body")
    if not isinstance(body, dict) or set(body) - {"Text"}:
        raise Refused(CODE, amazon_refused.HTML, 400)
    subject = _data(message.get("Subject"), "Subject", header=True)
    text = _data(body.get("Text"), "Body.Text")
    return subject, text


def _data(part: object, name: str, *, header: bool = False) -> str:
    if not isinstance(part, dict):
        raise Refused(CODE, f"{name} is required.", 400)
    amazon_common.unknown_keys(part, ("Data", "Charset"), CODE)
    if part.get("Charset") not in (None, "", "UTF-8"):
        raise Refused(CODE, amazon_refused.CHARSET, 400)
    read = amazon_common.header_text if header else amazon_common.text_of
    return read(part.get("Data"), f"{name}.Data", CODE)


def _xml(action: str, result: str, request_id: str) -> str:
    return (
        f'<{action}Response xmlns="{NS}">'
        f"<{action}Result>{result}</{action}Result>"
        f"<ResponseMetadata><RequestId>{escape(request_id)}</RequestId></ResponseMetadata>"
        f"</{action}Response>"
    )
