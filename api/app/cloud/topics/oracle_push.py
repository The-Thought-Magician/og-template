"""Oracle Notifications' pushes: a message to an https address, a confirmation to it, or an email.

A push to an https address is signed with the server's own key, RSA with SHA-256. The signed text
is the timestamp header, a newline, and the body. Oracle's own signing steps are not in the sources
read, so this is our choice, and the docs say so. The certificate that checks it is served at
`CERT_PATH`, and each push names it in `X-OCI-NS-SigningCertURL`.

Oracle's retry rule: one try again at once, then waits of 1, 2, 4 ... 32 minutes, until the
subscription's retry duration is over. Any answer but 2xx is a failed try.
"""

import base64
import json
from datetime import datetime
from typing import Any

from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud.auth import public_url
from app.cloud.call import Refused
from app.cloud.topics import push, signing
from app.cloud.topics.oracle_shape import CLOUD, Req, invalid, stamp
from app.config import Settings
from app.models import CloudSubscription, CloudTopic

CERT_PATH = "/20181201/certificates/"
CERT_NAME = "oracle"
SIGN_NAME = "oracle"
SUBJECT = "Oracle Notifications of this server"
ANSWERS = push.Answers(ok=((200, 299),), retry_other=True)


def retry_for(delivery_ms: int) -> push.Retry:
    """One try again at once, then 60, 120 ... 1920 seconds, until the retry duration is over."""
    return push.Retry(
        first=60.0, largest=1920.0, doublings=5, immediate=1, within=delivery_ms / 1000
    )


def delivery_ms(sub: CloudSubscription) -> int:
    policy = sub.settings["deliveryPolicy"]
    return int(policy["backoffRetryPolicy"]["maxRetryDuration"])


def cert_url(settings: Settings) -> str:
    return f"{public_url(settings)}{CERT_PATH}{CERT_NAME}.pem"


def _sign(private: rsa.RSAPrivateKey, timestamp: str, body: bytes) -> str:
    signature = signing.sign_rsa(private, timestamp.encode() + b"\n" + body, "sha256")
    return base64.b64encode(signature).decode()


async def _queue(
    session: AsyncSession,
    settings: Settings,
    now: datetime,
    sub: CloudSubscription,
    request: dict[str, Any],
    body: bytes,
) -> None:
    try:
        await push.enqueue(
            session,
            cloud=CLOUD,
            request=request,
            body=body,
            retry=retry_for(delivery_ms(sub)),
            answers=ANSWERS,
            settings=settings,
            now=now,
            subscription_id=sub.id,
        )
    except push.PushRefused as refused:
        raise invalid(str(refused)) from None


async def notification(
    session: AsyncSession,
    settings: Settings,
    now: datetime,
    sub: CloudSubscription,
    topic: CloudTopic,
    *,
    body: bytes,
    title: str,
    message_id: str,
    kind: str,
    private: rsa.RSAPrivateKey,
) -> None:
    """Waits one message for one subscription. `kind` is RAW_TEXT or JSON, as the publish said."""
    if sub.protocol == "EMAIL":
        request = {"email": sub.endpoint, "subject": title or topic.name}
        await _queue(session, settings, now, sub, request, body)
        return
    timestamp = stamp(now)
    content = "application/json" if kind == "JSON" else "text/plain; charset=utf-8"
    headers = {
        "Content-Type": content,
        "X-OCI-NS-TopicOcid": str(topic.settings["ocid"]),
        "X-OCI-NS-TopicName": topic.name,
        "X-OCI-NS-MessageId": message_id,
        "X-OCI-NS-MessageType": "Notification",
        "X-OCI-NS-Timestamp": timestamp,
        "X-OCI-NS-Signature": _sign(private, timestamp, body),
        "X-OCI-NS-SignatureVersion": "1.0",
        "X-OCI-NS-SigningCertURL": cert_url(settings),
    }
    request = {"method": "POST", "url": sub.endpoint, "headers": headers}
    await _queue(session, settings, now, sub, request, body)


async def confirmation(
    session: AsyncSession,
    settings: Settings,
    now: datetime,
    sub: CloudSubscription,
    topic: CloudTopic,
    url: str,
) -> None:
    """Asks the endpoint to confirm: nothing is delivered before it does."""
    facts = {
        "ConfirmationURL": url,
        "SubscriptionId": sub.settings["ocid"],
        "TopicName": topic.name,
        "TopicOcid": topic.settings["ocid"],
    }
    if sub.protocol == "EMAIL":
        text = f"Confirm your subscription to {topic.name}: {url}".encode()
        request = {"email": sub.endpoint, "subject": "Confirm"}
        await _queue(session, settings, now, sub, request, text)
        return
    private = await signing.private_key(session, settings, SIGN_NAME)
    body = json.dumps(facts).encode()
    timestamp = stamp(now)
    headers = {
        "Content-Type": "application/json",
        "X-OCI-NS-ConfirmationURL": url,
        "X-OCI-NS-SubscriptionId": str(sub.settings["ocid"]),
        "X-OCI-NS-State": "Pending",
        "X-OCI-NS-MessageType": "SubscriptionConfirmation",
        "X-OCI-NS-Timestamp": timestamp,
        "X-OCI-NS-Signature": _sign(private, timestamp, body),
        "X-OCI-NS-SignatureVersion": "1.0",
        "X-OCI-NS-SigningCertURL": cert_url(settings),
    }
    request = {"method": "POST", "url": sub.endpoint, "headers": headers}
    await _queue(session, settings, now, sub, request, body)


async def certificate(req: Req) -> Response:
    """The certificate that checks our signatures. It is public, so it needs no sign-in."""
    if req.args["name"] != CERT_NAME:
        raise Refused("NotFound", "There is no such certificate.", 404)
    pem = await signing.certificate_pem(req.session, req.call.settings, SIGN_NAME, SUBJECT)
    return Response(
        pem,
        media_type="application/x-pem-file",
        headers={"opc-request-id": req.call.request.request_id},
    )
