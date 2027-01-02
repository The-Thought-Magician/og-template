"""Time-based codes (TOTP, RFC 6238) for Amazon Cognito on this machine: the software token MFA.

A seed is made for each user, sealed with CLOUD_SECRET, and given once as a base32 code to type
into an authenticator app. A code is six digits for a 30-second step, and one step either side is
allowed for a clock that is a little off. A code's step is kept, so one code is not taken twice.
SMS and email codes are not built here; their calls are refused in amazon_refused.py.
"""

import base64
import hashlib
import hmac
import secrets
import struct
from datetime import datetime
from typing import Any

from app.cloud.auth import box, server_secret
from app.cloud.call import Refused
from app.cloud.identity.amazon_common import Ask, invalid
from app.cloud.identity.tables_amazon import CognitoUser
from app.config import Settings

STEP_SECONDS = 30
DIGITS = 6
WINDOW = 1
SEED_BYTES = 20


def new_seed() -> bytes:
    return secrets.token_bytes(SEED_BYTES)


def secret_code(seed: bytes) -> str:
    """The seed as the base32 text an authenticator app reads."""
    return base64.b32encode(seed).decode().rstrip("=")


def code_at(seed: bytes, counter: int) -> str:
    """The code for one step, as RFC 4226 and RFC 6238 give it with HMAC-SHA1."""
    digest = hmac.new(seed, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % 10**DIGITS:0{DIGITS}d}"


def step_of(now: datetime) -> int:
    return int(now.timestamp()) // STEP_SECONDS


def matching_step(seed: bytes, code: str, now: datetime, after: int | None) -> int | None:
    """The step the code belongs to, within the window, or None.

    Steps not after `after` are spent and do not count."""
    # ASCII only: isdigit accepts other digits, and compare_digest refuses them as text.
    if len(code) != DIGITS or not code.isascii() or not code.isdigit():
        return None
    current = step_of(now)
    for step in range(current - WINDOW, current + WINDOW + 1):
        if after is not None and step <= after:
            continue
        if hmac.compare_digest(code_at(seed, step), code):
            return step
    return None


def seal(server: str, seed: bytes) -> bytes:
    return box(server).encrypt(seed)


def unseal(server: str, sealed: bytes) -> bytes:
    return box(server).decrypt(sealed)


def check_user_code(settings: Settings, user: CognitoUser, code: str, now: datetime) -> int:
    """Returns the step used, and raises when the code is wrong or spent. The caller stores it."""
    # A code is on only after a seed is verified, and nothing clears the seed after that.
    assert user.mfa_secret is not None
    seed = unseal(server_secret(settings), user.mfa_secret)
    step = matching_step(seed, code, now, user.mfa_step)
    if step is None:
        raise Refused("EnableSoftwareTokenMFAException", "Code mismatch.")
    return step


async def associate(ask: Ask, user: CognitoUser) -> dict[str, Any]:
    """Makes a new seed for the user and keeps it until it is verified."""
    # Once a code is on, a new seed must not replace it: a caller with only an access token could
    # otherwise swap the authenticator and then sign in with a code it made itself.
    if user.mfa_on:
        raise Refused("NotAuthorizedException", "The authenticator is already set up.")
    seed = new_seed()
    user.mfa_secret = seal(server_secret(ask.call.settings), seed)
    user.mfa_verified = False
    user.mfa_step = None
    user.updated_at = ask.now
    return {"SecretCode": secret_code(seed)}


async def verify(ask: Ask, user: CognitoUser, code: str) -> dict[str, Any]:
    """Checks the first code from the new seed. Right: the token is verified and on."""
    if user.mfa_secret is None:
        raise Refused("SoftwareTokenMFANotFoundException", "Software token MFA is not set up.")
    step = check_user_code(ask.call.settings, user, code, ask.now)
    user.mfa_verified = True
    user.mfa_on = True
    user.mfa_step = step
    user.updated_at = ask.now
    return {"Status": "SUCCESS"}


def set_preference(ask: Ask, user: CognitoUser, settings: dict[str, Any]) -> None:
    """Turns the code at sign-in on or off. Turning it on needs a verified token."""
    enabled = settings.get("Enabled")
    if not isinstance(enabled, bool):
        raise invalid("SoftwareTokenMfaSettings needs a true or false Enabled.")
    if enabled and not user.mfa_verified:
        raise Refused("MFAMethodNotFoundException", "Software token MFA is not set up yet.")
    user.mfa_on = enabled
    user.updated_at = ask.now
