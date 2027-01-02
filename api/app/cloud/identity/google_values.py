"""Values of the Identity Platform calls: the error body, the checks of what a client sends, the
ids, and the user as the cloud writes it.

Errors are Identity Platform's: the message is the code, then ` : ` and a sentence, which is how
the official clients read them. Passwords are checked for length only here; the hash is the app's.
"""

import json
import re
import secrets
import string
from datetime import datetime
from typing import Any

from starlette.responses import Response

from app.cloud.call import Refused
from app.cloud.identity.tables_google import CloudIdentityUser

# Identity Platform's own minimum and our maximum. The minimum is the default of the cloud's policy
# (not confirmed in the sources; see the facts file).
PASSWORD_MIN = 6
PASSWORD_MAX = 4096
EMAIL_MAX = 320
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,63}$")
LOCAL_ID_LENGTH = 28
ALPHABET = string.ascii_letters + string.digits
FIELD_MAX = 4096


def refusal(code: str, sentence: str, status: int = 400) -> Refused:
    return Refused(code, sentence, status)


def error_response(refused: Refused) -> Response:
    """The cloud's error body. The message is `CODE : sentence`, as the official clients read it."""
    message = f"{refused.code} : {refused.message}" if refused.message else refused.code
    error = {
        "code": refused.status,
        "message": message,
        "errors": [{"message": message, "domain": "global", "reason": "invalid"}],
    }
    return Response(json.dumps({"error": error}), refused.status, media_type="application/json")


def parse_object(raw: bytes) -> dict[str, Any]:
    """The body as a JSON object. An empty body is an empty object."""
    if not raw.strip():
        return {}
    try:
        data: object = json.loads(raw)
    except ValueError:
        raise refusal("INVALID_ARGUMENT", "The body is not JSON.") from None
    if not isinstance(data, dict):
        raise refusal("INVALID_ARGUMENT", "The body must be a JSON object.")
    return data


def text_of(body: dict[str, Any], name: str, limit: int = FIELD_MAX) -> str | None:
    """A string field, or None when it is absent or empty. Any other type is refused."""
    value = body.get(name)
    if value is None or value == "":
        return None
    if not isinstance(value, str):
        raise refusal("INVALID_ARGUMENT", f"{name} must be a string.")
    if len(value) > limit or "\x00" in value:
        raise refusal("INVALID_ARGUMENT", f"{name} is too long or holds a character not allowed.")
    return value


def flag_of(body: dict[str, Any], name: str) -> bool | None:
    value = body.get(name)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise refusal("INVALID_ARGUMENT", f"{name} must be true or false.")
    return value


def email_of(raw: str | None) -> str | None:
    """The email in lower case, checked. None when absent."""
    if raw is None:
        return None
    email = raw.strip().lower()
    if len(email) > EMAIL_MAX or not EMAIL.match(email):
        raise refusal("INVALID_EMAIL", "The email address is badly formatted.")
    return email


def password_of(raw: str | None) -> str:
    if not raw:
        raise refusal("MISSING_PASSWORD", "A password is needed.")
    if len(raw) < PASSWORD_MIN:
        raise refusal("WEAK_PASSWORD", f"Password should be at least {PASSWORD_MIN} characters.")
    return raw


def new_local_id() -> str:
    """A 28 character id, as the cloud's look. Made from the system's random source."""
    return "".join(secrets.choice(ALPHABET) for _ in range(LOCAL_ID_LENGTH))


def millis(moment: datetime | None) -> str | None:
    """A time as milliseconds in a string, as the cloud writes account times."""
    if moment is None:
        return None
    return str(int(moment.timestamp() * 1000))


def user_json(row: CloudIdentityUser, factors: list[dict[str, Any]]) -> dict[str, Any]:
    """An account as the cloud's account record. Empty fields are left out, as the cloud leaves
    them out. The password hash is never sent."""
    provider = []
    if row.password_hash and row.email:
        provider.append(
            {
                "providerId": "password",
                "federatedId": row.email,
                "email": row.email,
                "rawId": row.email,
                "displayName": row.display_name or "",
                "photoUrl": row.photo_url or "",
            }
        )
    found: dict[str, Any] = {
        "localId": row.local_id,
        "email": row.email,
        "emailVerified": row.email_verified,
        "displayName": row.display_name,
        "photoUrl": row.photo_url,
        "phoneNumber": row.phone_number,
        "disabled": row.disabled,
        "validSince": str(row.valid_since),
        "createdAt": millis(row.created_at),
        "lastLoginAt": millis(row.last_login_at),
        "passwordUpdatedAt": millis(row.password_updated_at),
        "providerUserInfo": provider,
        "customAttributes": json.dumps(row.custom_attributes, sort_keys=True),
        "mfaInfo": factors,
    }
    return {key: value for key, value in found.items() if value not in (None, "", [])}
