"""Google's pushes: a Pub/Sub push subscription and a Cloud Tasks HTTP task both wait in the
topics' push sender, with Google's answers and retry rules. A push may carry an OIDC token that
our own signing key makes. The key is served at /google/push/keys, so a receiver can check it.

The token is made when the push is queued, so it lasts an hour from then. A push retried after
that hour reaches its receiver with an old token; that is a known gap, noted in the docs.
"""

import base64
import json
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import public_url
from app.cloud.call import Refused
from app.cloud.topics import push, signing
from app.config import Settings
from app.models import CloudFeed, CloudPush

KEY = "google-push"
TOKEN_LIFETIME = 3600
PUBSUB_ANSWERS = push.Answers(
    ok=((102, 102), (200, 200), (201, 201), (202, 202), (204, 204)), retry_other=True
)
# A task that gets any other status, or a redirect, is tried again: redirects are not followed.
TASK_ANSWERS = push.Answers(ok=((200, 299),), retry_other=True)
# Cloud Tasks' own defaults, as the docs' queue example shows them (not confirmed as defaults).
TASK_RETRY = {
    "maxAttempts": 100,
    "maxRetryDuration": 0,
    "minBackoff": 0.1,
    "maxBackoff": 3600,
    "maxDoublings": 16,
}
TASK_WINDOW = timedelta(days=31)
PUBSUB_DEFAULT_RETRY = (10.0, 600.0)
PUBSUB_DOUBLINGS = 30


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


async def bearer(
    session: AsyncSession, settings: Settings, email: str, audience: str, now: datetime
) -> str:
    """A Bearer header with an OIDC token of our key: the receiver checks iss, aud and email."""
    key = await signing.private_key(session, settings, KEY)
    issued = int(now.timestamp())
    header = {"alg": "RS256", "kid": KEY, "typ": "JWT"}
    claims = {
        "iss": public_url(settings),
        "aud": audience,
        "azp": email,
        "email": email,
        "email_verified": True,
        "sub": email,
        "iat": issued,
        "exp": issued + TOKEN_LIFETIME,
    }
    signing_input = ".".join(
        _b64(json.dumps(part, separators=(",", ":")).encode()) for part in (header, claims)
    )
    signature = signing.sign_rsa(key, signing_input.encode(), "sha256")
    return f"Bearer {signing_input}.{_b64(signature)}"


async def signer(
    session: AsyncSession, settings: Settings, request: dict[str, Any], url: str, now: datetime
) -> dict[str, str]:
    """The Authorization header of a signed push. The sender calls this when it sends the push, so
    a retry made days later still carries a token that is alive."""
    oidc = request["oidc"]
    audience = oidc.get("audience") or url
    return {"Authorization": await bearer(session, settings, str(oidc["email"]), audience, now)}


# The sender signs the pushes of this cloud that carry an `oidc` field in their request.
push.SIGNERS["google"] = signer


def pubsub_retry(settings_of: dict[str, Any], within: float) -> push.Retry:
    """The subscription's retry policy. Pub/Sub keeps resending until the message expires."""
    low, high = PUBSUB_DEFAULT_RETRY
    policy = settings_of.get("retry", {})
    return push.Retry(
        first=float(policy.get("minimum", low)),
        largest=float(policy.get("maximum", high)),
        doublings=PUBSUB_DOUBLINGS,
        within=within,
    )


def task_retry(rules: dict[str, Any]) -> push.Retry:
    """Cloud Tasks' retry config: `maxAttempts` -1 is unlimited, `maxRetryDuration` 0 is the
    31 day task retention."""
    attempts = int(rules["maxAttempts"])
    window = float(rules["maxRetryDuration"])
    return push.Retry(
        first=float(rules["minBackoff"]),
        largest=float(rules["maxBackoff"]),
        doublings=int(rules["maxDoublings"]),
        attempts=None if attempts < 0 else attempts,
        within=window or TASK_WINDOW.total_seconds(),
    )


async def queue_push(
    session: AsyncSession,
    settings: Settings,
    *,
    feed: CloudFeed,
    request: dict[str, Any],
    body: bytes,
    retry: push.Retry,
    answers: push.Answers,
    now: datetime,
    at: datetime | None = None,
) -> CloudPush:
    """Waits one push for the sender. A URL the sender would not call is refused here, with the
    sentence the sender gives, so nothing is queued that could not be sent."""
    try:
        return await push.enqueue(
            session,
            cloud="google",
            request=request,
            body=body,
            retry=retry,
            answers=answers,
            settings=settings,
            now=now,
            at=at,
            feed_id=feed.id,
        )
    except push.PushRefused as refused:
        raise Refused("INVALID_ARGUMENT", str(refused), 400) from None


async def signing_keys(session: AsyncSession, settings: Settings) -> dict[str, Any]:
    """The JSON Web Key Set of our push key, as the address /google/push/keys serves it."""
    key = await signing.private_key(session, settings, KEY)
    return {"keys": [signing.jwk(key.public_key(), KEY)]}
