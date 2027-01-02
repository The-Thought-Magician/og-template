"""The parts of an SNS message that are signed: the notification envelope, the confirmation of a
subscription, the headers of an http push, and the certificate the signature is checked with.

The signature is SNS's version 2: RSA with SHA-256 over the names and values of the fields,
sorted by name, each line ending in a newline. The key is the server's own, made once by
app/cloud/topics/signing.py, so a receiver must trust our certificate, not AWS's.
"""

import base64
import urllib.parse
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.topics import signing
from app.config import Settings

SIGNING = "sns"
SUBJECT = "topic message signing"
CERT_PATH = "/sns/certificate.pem"
SIGNATURE_VERSION = "2"
AGENT = "Amazon Simple Notification Service Agent"
CONFIRM_TEXT = (
    "You have chosen to subscribe to the topic {arn}.\n"
    "To confirm the subscription, visit the SubscribeURL included in this message."
)


def link(settings: Settings, action: str, **params: str) -> str:
    """An address of this server that runs one action, with no signature: SNS sends these."""
    query = urllib.parse.urlencode({"Action": action, **params})
    return f"{auth.public_url(settings)}/?{query}"


def certificate_url(settings: Settings) -> str:
    return f"{auth.public_url(settings)}{CERT_PATH}"


def headers(
    kind: str, message_id: str, topic_arn: str, sub_arn: str, content_type: str
) -> dict[str, str]:
    return {
        "x-amz-sns-message-type": kind,
        "x-amz-sns-message-id": message_id,
        "x-amz-sns-topic-arn": topic_arn,
        "x-amz-sns-subscription-arn": sub_arn,
        "Content-Type": content_type,
        "User-Agent": AGENT,
    }


async def certificate(session: AsyncSession, settings: Settings) -> str:
    return await signing.certificate_pem(session, settings, SIGNING, SUBJECT)


def _string_to_sign(fields: dict[str, str]) -> bytes:
    return "".join(f"{name}\n{fields[name]}\n" for name in sorted(fields)).encode()


async def _signature(session: AsyncSession, settings: Settings, fields: dict[str, str]) -> str:
    key = await signing.private_key(session, settings, SIGNING)
    data = _string_to_sign(fields)
    return base64.b64encode(signing.sign_rsa(key, data, "sha256")).decode()


async def notification(
    session: AsyncSession,
    settings: Settings,
    *,
    topic_arn: str,
    message_id: str,
    timestamp: str,
    subject: str | None,
    message: str,
    attributes: dict[str, Any],
    unsubscribe: str,
) -> dict[str, Any]:
    """The JSON a subscriber gets for a message, signed over its fields."""
    fields = {
        "Message": message,
        "MessageId": message_id,
        "Timestamp": timestamp,
        "TopicArn": topic_arn,
        "Type": "Notification",
    }
    body: dict[str, Any] = {"Type": "Notification", "MessageId": message_id, "TopicArn": topic_arn}
    if subject is not None:
        fields["Subject"] = subject
        body["Subject"] = subject
    body["Message"] = message
    body["Timestamp"] = timestamp
    body["SignatureVersion"] = SIGNATURE_VERSION
    body["Signature"] = await _signature(session, settings, fields)
    body["SigningCertURL"] = certificate_url(settings)
    body["UnsubscribeURL"] = unsubscribe
    if attributes:
        body["MessageAttributes"] = attributes
    return body


async def confirmation(
    session: AsyncSession,
    settings: Settings,
    *,
    topic_arn: str,
    token: str,
    message_id: str,
    timestamp: str,
) -> dict[str, Any]:
    """The JSON a subscriber gets to confirm its subscription. The link is its SubscribeURL."""
    subscribe = link(settings, "ConfirmSubscription", TopicArn=topic_arn, Token=token)
    message = CONFIRM_TEXT.format(arn=topic_arn)
    fields = {
        "Message": message,
        "MessageId": message_id,
        "SubscribeURL": subscribe,
        "Timestamp": timestamp,
        "Token": token,
        "TopicArn": topic_arn,
        "Type": "SubscriptionConfirmation",
    }
    return {
        "Type": "SubscriptionConfirmation",
        "MessageId": message_id,
        "Token": token,
        "TopicArn": topic_arn,
        "Message": message,
        "SubscribeURL": subscribe,
        "Timestamp": timestamp,
        "SignatureVersion": SIGNATURE_VERSION,
        "Signature": await _signature(session, settings, fields),
        "SigningCertURL": certificate_url(settings),
    }
