"""Checks of what a caller sends to the Oracle IAM calls.

Each check returns the plain value or raises the cloud's own `InvalidParameter` or
`MissingParameter` with a plain sentence. Nothing from a body reaches SQL, a shell line or a file
path; a policy statement is read into a small tree of parts and is never run.
"""

import re
from datetime import datetime
from typing import Any

from app.cloud.call import Refused
from app.cloud.identity.settings_oracle import IdentityOracleSettings

LIMIT_DEFAULT = 100  # not confirmed: the cloud's own default page size
LIMIT_MAX = 1000
NAME_MAX = 100
TEXT_MAX = 400
TAG_KEY_MAX = 128
TAG_VALUE_MAX = 256
TAG_MAX = 64
CAPABILITIES = (
    "canUseConsolePassword",
    "canUseApiKeys",
    "canUseAuthTokens",
    "canUseSmtpCredentials",
    "canUseDBCredentials",
    "canUseCustomerSecretKeys",
)
EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}\.[^@\s]{2,}$")
CONTROL = re.compile(r"[\x00-\x1f\x7f]")
VERBS = frozenset({"Allow", "Endorse", "Admit"})


def invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def missing(field: str) -> Refused:
    return Refused("MissingParameter", f"{field} is required.", 400)


def limit_of(query: dict[str, str] | Any) -> int:
    raw = query.get("limit", str(LIMIT_DEFAULT))
    if not raw.isdecimal():
        raise invalid("limit must be a whole number.")
    limit = int(raw)
    if not 1 <= limit <= LIMIT_MAX:
        raise invalid(f"limit must be 1 to {LIMIT_MAX}.")
    return limit


def name_of(value: dict[str, Any], field: str = "name") -> str:
    """A required name: text of 1 to 100 characters with no control characters."""
    raw = value.get(field)
    if raw is None or raw == "":
        raise missing(field)
    if not isinstance(raw, str) or len(raw) > NAME_MAX or CONTROL.search(raw):
        raise invalid(f"{field} must be text of 1 to {NAME_MAX} characters.")
    return raw


def text_of(value: dict[str, Any], field: str = "description") -> str:
    """Optional text; missing is ''."""
    raw = value.get(field, "")
    if raw is None:
        return ""
    if not isinstance(raw, str) or len(raw) > TEXT_MAX or CONTROL.search(raw):
        raise invalid(f"{field} must be text of up to {TEXT_MAX} characters.")
    return raw


def email_of(value: dict[str, Any]) -> str | None:
    raw = value.get("email")
    if raw is None:
        return None
    if not isinstance(raw, str) or not EMAIL.match(raw):
        raise invalid("email must be an email address.")
    return raw


def bool_of(value: dict[str, Any], field: str) -> bool:
    raw = value.get(field)
    if not isinstance(raw, bool):
        raise invalid(f"{field} must be true or false.")
    return raw


def tags_of(value: dict[str, Any]) -> dict[str, Any]:
    """Freeform tags of text, and defined tags of namespace, key and text. Kept as
    {"freeform": {...}, "defined": {...}} in one column."""
    # Only a missing or null part is empty; a list or a number is refused, not read as empty.
    freeform = value.get("freeformTags")
    defined = value.get("definedTags")
    freeform = {} if freeform is None else freeform
    defined = {} if defined is None else defined
    if not isinstance(freeform, dict) or not isinstance(defined, dict):
        raise invalid("freeformTags and definedTags must be objects.")
    pairs = list(freeform.items()) + [
        (key, text)
        for space in defined.values()
        if isinstance(space, dict)
        for key, text in space.items()
    ]
    if len(pairs) > TAG_MAX:
        raise invalid(f"A resource holds at most {TAG_MAX} tags.")
    for key, text in pairs:
        if not isinstance(key, str) or not isinstance(text, str):
            raise invalid("A tag is a text key with a text value.")
        if not 1 <= len(key) <= TAG_KEY_MAX or len(text) > TAG_VALUE_MAX:
            raise invalid("A tag key is 1 to 128 characters and a value up to 256.")
    for space in defined.values():
        if not isinstance(space, dict):
            raise invalid("A defined tag namespace holds an object of tags.")
    return {"freeform": dict(freeform), "defined": dict(defined)}


def tags_json(tags: dict[str, Any] | None) -> dict[str, Any]:
    """The tags as the cloud's answer shows them."""
    tags = tags or {}
    return {"freeformTags": tags.get("freeform", {}), "definedTags": tags.get("defined", {})}


def capabilities_of(value: dict[str, Any]) -> dict[str, bool]:
    """Only the six capabilities the cloud names; each is true or false, and the rest are kept."""
    unknown = set(value) - set(CAPABILITIES)
    if unknown:
        raise invalid("A capability is not one the cloud names.")
    return {name: bool_of(value, name) for name in value}


def when_of(value: dict[str, Any], field: str) -> datetime | None:
    """An optional time in RFC 3339, with a zone."""
    raw = value.get(field)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise invalid(f"{field} must be a time.")
    try:
        when = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise invalid(f"{field} must be a time in RFC 3339.") from None
    if when.tzinfo is None:
        raise invalid(f"{field} must be a time with a zone.")
    return when


def statements_of(value: dict[str, Any], settings: IdentityOracleSettings) -> list[str]:
    raw = value.get("statements")
    if raw is None:
        raise missing("statements")
    if not isinstance(raw, list) or not 1 <= len(raw) <= settings.policy_statements_max:
        raise invalid(f"statements must be a list of 1 to {settings.policy_statements_max} lines.")
    for line in raw:
        if not isinstance(line, str):
            raise invalid("Each statement is text.")
        parse_statement(line, settings.policy_statement_chars)
    return raw


def parse_statement(text: str, chars: int) -> dict[str, str | None]:
    """A policy line as a small tree: verb, subject, verbs, location and condition. The line is
    checked and kept, and it is never run here."""
    if len(text) > chars or CONTROL.search(text):
        raise invalid(f"A statement is up to {chars} characters with no control characters.")
    words = text.split()
    if len(words) >= 5 and words[0] == "Define":
        if words[1] != "tenancy" or words[3] != "as" or not words[4].startswith("ocid1."):
            raise invalid("A define statement reads: Define tenancy <alias> as <ocid>.")
        return {
            "verb": "define",
            "alias": words[2],
            "subject": None,
            "to": None,
            "in": None,
            "where": None,
        }
    if not words or words[0] not in VERBS:
        raise invalid("A statement starts with Allow, Endorse, Admit or Define.")
    subject, sep, rest = " ".join(words[1:]).partition(" to ")
    if not sep or not subject.strip():
        raise invalid("A statement needs a subject, then ' to ' and the verbs.")
    verbs, sep, place = rest.partition(" in ")
    if not sep or not verbs.strip():
        raise invalid("A statement needs the verbs, then ' in ' and the location.")
    location, _, condition = place.partition(" where ")
    return {
        "verb": words[0].lower(),
        "subject": subject.strip(),
        "to": verbs.strip(),
        "in": location.strip(),
        "where": condition.strip() or None,
    }
