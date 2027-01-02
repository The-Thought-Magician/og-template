"""Oracle Vault's values: the JSON of each object, the checks on what a caller sends, the generated
values, the rules of a secret and the times of a version. The operations are in oracle.py."""

import base64
import hashlib
import hmac
import json
import re
import secrets
import string
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from app.cloud.call import Refused
from app.models import CloudSecret, CloudSecretVersion

OCID = "ocid1.vaultsecret.oc1.."
DAY = timedelta(days=1)
# Deletion of a secret and of a version: 1 to 30 days from now.
# The version window is not confirmed by the cloud's docs.
DELETE_DAYS = 30
ABSOLUTE_EXPIRY_DAYS = 365
VERSION_EXPIRY_DAYS = 90
# A retry token is good for 24 hours.
RETRY_LIFETIME = timedelta(hours=24)
NAME_MAX = 255
TEXT_MAX = 512
ID_MAX = 512
# The largest value, as the bundle limit in the cloud's docs (decoded size; not confirmed).
CONTENT_MAX = 25 * 1024
LIMIT_DEFAULT = 50
LIMIT_MAX = 1000
LIFECYCLE = ("ACTIVE", "PENDING_DELETION")
STAGES = frozenset({"CURRENT", "PENDING", "LATEST", "PREVIOUS", "DEPRECATED"})
PASSPHRASE_TEMPLATES = frozenset({"SECRETS_DEFAULT_PASSWORD", "DBAAS_DEFAULT_PASSWORD"})
KEY_TEMPLATES = {"RSA_2048": 2048, "RSA_3072": 3072, "RSA_4096": 4096}
BYTES_TEMPLATES = {"BYTES_512": 512, "BYTES_1024": 1024}
GENERATION_TEMPLATES = {
    "PASSPHRASE": PASSPHRASE_TEMPLATES,
    "SSH_KEY": frozenset(KEY_TEMPLATES),
    "BYTES": frozenset(BYTES_TEMPLATES),
}
# The passphrase length and characters are not confirmed by the cloud's docs.
PASSPHRASE_DEFAULT = 32
PASSPHRASE_MAX = 256
PASSPHRASE_ALPHABET = string.ascii_letters + string.digits + "#_-"
MISSING = Refused(
    "NotAuthorizedOrNotFound",
    "The secret does not exist, or you are not authorized to use it.",
    404,
)


@dataclass(frozen=True)
class Content:
    """A value to store as a version: the plain bytes, its stage, and its name if given."""

    plain: bytes
    stage: str = "CURRENT"
    name: str | None = None
    generated: bool = False


def invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def ocid(row_id: int) -> str:
    return f"{OCID}{row_id:x}"


def row_number(value: str) -> int:
    """The row number in a secret's OCID. Any other text is not a secret of ours."""
    if not value.startswith(OCID):
        raise MISSING
    digits = value[len(OCID) :]
    if not re.fullmatch(r"[0-9a-f]{1,15}", digits):
        raise MISSING
    return int(digits, 16)


def timestamp(when: datetime | None) -> str | None:
    """RFC 3339 in UTC with a trailing Z, the form the official clients read."""
    if when is None:
        return None
    return when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def when_stored(text: str) -> datetime:
    return datetime.fromisoformat(text)


def _stored(text: object) -> datetime | None:
    return when_stored(text) if isinstance(text, str) else None


def body_of(raw: bytes) -> dict[str, Any]:
    """The JSON object a call sends. An empty body is an empty object."""
    if not raw.strip():
        return {}
    try:
        data: object = json.loads(raw)
    except (ValueError, RecursionError):
        raise Refused("CannotParseRequest", "The body is not JSON.", 400) from None
    if not isinstance(data, dict):
        raise Refused("CannotParseRequest", "The body must be a JSON object.", 400)
    return data


def text(body: dict[str, Any], key: str, limit: int = NAME_MAX) -> str | None:
    """An optional text: a string of up to `limit` characters, without a NUL character."""
    value = body.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid(f"{key} must be a string.")
    if "\x00" in value:
        raise invalid(f"{key} has a character that cannot be stored.")
    if len(value) > limit:
        raise invalid(f"{key} is longer than {limit} characters.")
    return value


def required_text(body: dict[str, Any], key: str, limit: int = NAME_MAX) -> str:
    value = text(body, key, limit)
    if not value:
        raise Refused("MissingParameter", f"{key} is required.", 400)
    return value


def mapping(body: dict[str, Any], key: str) -> dict[str, Any]:
    value = body.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise invalid(f"{key} must be an object.")
    return value


def flag(body: dict[str, Any], key: str) -> bool:
    value = body.get(key, False)
    if not isinstance(value, bool):
        raise invalid(f"{key} must be true or false.")
    return value


def choice(value: str | None, allowed: tuple[str, ...], name: str) -> str | None:
    if value is None or value in allowed:
        return value
    raise invalid(f"{name} must be one of {', '.join(allowed)}.")


def int_value(value: str, name: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise invalid(f"{name} must be a whole number.") from None


def limit_of(query: dict[str, str]) -> int:
    limit = int_value(query.get("limit", str(LIMIT_DEFAULT)), "limit")
    if not 1 <= limit <= LIMIT_MAX:
        raise invalid(f"limit must be 1 to {LIMIT_MAX}.")
    return limit


def when_given(value: object, name: str) -> datetime:
    """A time with a zone, in RFC 3339."""
    if not isinstance(value, str):
        raise invalid(f"{name} must be a time.")
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise invalid(f"{name} must be a time such as 2027-01-31T00:00:00Z.") from None
    if when.tzinfo is None:
        raise invalid(f"{name} must include a zone, such as Z.")
    return when


def _within(when: datetime, now: datetime, days: int, name: str) -> None:
    if not now + DAY <= when <= now + timedelta(days=days):
        raise invalid(f"{name} must be 1 to {days} days from now.")


def deletion_time(value: object, now: datetime) -> datetime:
    """When a secret or a version is destroyed. Without a time, the default is 30 days."""
    if value is None:
        return now + timedelta(days=DELETE_DAYS)
    when = when_given(value, "timeOfDeletion")
    _within(when, now, DELETE_DAYS, "timeOfDeletion")
    return when


def _version_days(value: object) -> int:
    """A version expiry such as P30D. The format is not confirmed by the cloud's docs."""
    found = re.fullmatch(r"P(\d{1,3})D", value) if isinstance(value, str) else None
    if found is None or not 1 <= int(found[1]) <= VERSION_EXPIRY_DAYS:
        raise invalid("secretVersionExpiryInterval must be from P1D to P90D.")
    return int(found[1])


def rules(items: object, now: datetime) -> tuple[dict[str, Any], datetime | None]:
    """The rules of a secret, as stored, and its absolute expiry if it has one."""
    if items is None:
        items = []
    if not isinstance(items, list):
        raise invalid("secretRules must be a list.")
    stored: dict[str, Any] = {
        "list": [],
        "versionDays": None,
        "blocked": False,
        "reuse": False,
        "reuseDeleted": False,
    }
    absolute: datetime | None = None
    seen: set[str] = set()
    for rule in items:
        if not isinstance(rule, dict):
            raise invalid("Each secret rule must be an object.")
        kind = rule.get("ruleType")
        if kind is None:
            raise Refused("MissingParameter", "ruleType is required.", 400)
        if kind in seen:
            raise invalid(f"A secret can have only one {kind}.")
        seen.add(str(kind))
        if kind == "SECRET_EXPIRY_RULE":
            absolute = _expiry_rule(rule, stored, now)
        elif kind == "SECRET_REUSE_RULE":
            stored["reuse"] = True
            stored["reuseDeleted"] = flag(rule, "isEnforcedOnDeletedSecretVersions")
            stored["list"].append(
                {
                    "ruleType": kind,
                    "isEnforcedOnDeletedSecretVersions": stored["reuseDeleted"],
                }
            )
        else:
            raise invalid("ruleType must be SECRET_EXPIRY_RULE or SECRET_REUSE_RULE.")
    return stored, absolute


def _expiry_rule(rule: dict[str, Any], stored: dict[str, Any], now: datetime) -> datetime | None:
    days = None
    if rule.get("secretVersionExpiryInterval") is not None:
        days = _version_days(rule["secretVersionExpiryInterval"])
    absolute = None
    if rule.get("timeOfAbsoluteExpiry") is not None:
        absolute = when_given(rule["timeOfAbsoluteExpiry"], "timeOfAbsoluteExpiry")
        _within(absolute, now, ABSOLUTE_EXPIRY_DAYS, "timeOfAbsoluteExpiry")
    stored["versionDays"] = days
    stored["blocked"] = flag(rule, "isSecretContentRetrievalBlockedOnExpiry")
    stored["list"].append(
        {
            "ruleType": "SECRET_EXPIRY_RULE",
            "secretVersionExpiryInterval": None if days is None else f"P{days}D",
            "timeOfAbsoluteExpiry": timestamp(absolute),
            "isSecretContentRetrievalBlockedOnExpiry": stored["blocked"],
        }
    )
    return absolute


def parse_content(details: object) -> Content:
    """A value a caller sends: BASE64 text, a stage and an optional version name."""
    if not isinstance(details, dict):
        raise invalid("secretContent must be an object.")
    if details.get("contentType") != "BASE64":
        raise invalid("contentType must be BASE64.")
    data = details.get("content")
    if data is None:
        raise Refused("MissingParameter", "content is required.", 400)
    if not isinstance(data, str):
        raise invalid("content must be a string.")
    try:
        plain = base64.b64decode(data, validate=True)
    except ValueError:
        raise invalid("content is not valid base64.") from None
    if len(plain) > CONTENT_MAX:
        raise Refused("PayloadTooLarge", "The value is larger than 25 KB.", 413)
    stage = choice(details.get("stage") or "CURRENT", ("CURRENT", "PENDING"), "stage")
    return Content(plain, stage or "CURRENT", text(details, "name"))


def generation(value: object) -> dict[str, Any] | None:
    """A generation context, checked and kept as the caller sent it."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise invalid("secretGenerationContext must be an object.")
    if "secretTemplate" in value:
        raise Refused("MethodNotImplemented", "Secret templates are not built yet.", 501)
    kind = value.get("generationType")
    if kind not in GENERATION_TEMPLATES:
        raise invalid("generationType must be PASSPHRASE, SSH_KEY or BYTES.")
    template = value.get("generationTemplate")
    if template not in GENERATION_TEMPLATES[kind]:
        raise invalid(f"generationTemplate is not one of {kind}'s templates.")
    if kind != "PASSPHRASE":
        if "passphraseLength" in value:
            raise invalid("passphraseLength is only for PASSPHRASE.")
        return {"generationType": kind, "generationTemplate": template}
    length = value.get("passphraseLength", PASSPHRASE_DEFAULT)
    if isinstance(length, bool) or not isinstance(length, int) or not 1 <= length <= PASSPHRASE_MAX:
        raise invalid(f"passphraseLength must be 1 to {PASSPHRASE_MAX}.")
    return {"generationType": kind, "generationTemplate": template, "passphraseLength": length}


def generated(context: dict[str, Any]) -> Content:
    """A new value made by the cloud's generator: a passphrase, an SSH key or random bytes."""
    kind = context["generationType"]
    if kind == "PASSPHRASE":
        plain = "".join(
            secrets.choice(PASSPHRASE_ALPHABET) for _ in range(context["passphraseLength"])
        ).encode()
    elif kind == "SSH_KEY":
        key = rsa.generate_private_key(65537, KEY_TEMPLATES[context["generationTemplate"]])
        plain = key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    else:
        plain = secrets.token_bytes(BYTES_TEMPLATES[context["generationTemplate"]])
    return Content(plain, generated=True)


def reuse_mark(server_secret: str, plain: bytes) -> str:
    """Tells two values apart without keeping either. Keyed, so it is not a plain hash."""
    return hmac.new(server_secret.encode(), plain, hashlib.sha256).hexdigest()


def retry_record(op: str, token: str | None, now: datetime) -> dict[str, str] | None:
    if token is None:
        return None
    return {"op": op, "token": token, "at": timestamp(now) or ""}


def replayed(record: dict[str, str] | None, op: str, token: str | None, now: datetime) -> bool:
    """Whether this token already did this operation. Refused once the token is a day old."""
    if token is None or record is None or record.get("op") != op or record.get("token") != token:
        return False
    if now - when_stored(record["at"]) > RETRY_LIFETIME:
        raise Refused("InvalidatedRetryToken", "The retry token is over 24 hours old.", 409)
    return True


def lifecycle(row: CloudSecret) -> str:
    return "PENDING_DELETION" if row.deleted_at is not None else "ACTIVE"


def delete_at(version: CloudSecretVersion) -> datetime | None:
    return _stored(version.settings.get("deleteAt"))


def readable(version: CloudSecretVersion, now: datetime) -> bool:
    """Whether the value can still be read: it exists and its deletion time is not past."""
    gone = delete_at(version)
    return version.state == "ACTIVE" and (gone is None or gone > now)


def pending(version: CloudSecretVersion, now: datetime) -> bool:
    gone = delete_at(version)
    return version.state == "ACTIVE" and gone is not None and gone > now


def expired(row: CloudSecret, version: CloudSecretVersion, now: datetime) -> bool:
    """Whether retrieval is blocked because the secret or the version has expired."""
    if not row.settings["rules"]["blocked"]:
        return False
    limits = [row.expires_at, _stored(version.settings.get("expiresAt"))]
    return any(limit is not None and limit <= now for limit in limits)


def version_choice(query: dict[str, str]) -> tuple[str, Any]:
    """Which version a bundle call asks for: one number, name or stage. The default is CURRENT."""
    given = [key for key in ("versionNumber", "secretVersionName", "stage") if key in query]
    if len(given) > 1:
        raise invalid("Give only one of versionNumber, secretVersionName and stage.")
    if not given:
        return ("stage", "CURRENT")
    if given[0] == "versionNumber":
        return ("number", int_value(query["versionNumber"], "versionNumber"))
    if given[0] == "secretVersionName":
        return ("name", query["secretVersionName"])
    if query["stage"] not in STAGES:
        raise invalid("stage must be CURRENT, PENDING, LATEST, PREVIOUS or DEPRECATED.")
    return ("stage", query["stage"])


def pick(
    versions: list[CloudSecretVersion], chosen: tuple[str, Any], now: datetime
) -> CloudSecretVersion | None:
    kind, value = chosen
    if kind == "number":
        return next((v for v in versions if v.number == value), None)
    if kind == "name":
        return next((v for v in versions if v.name == value), None)
    if value == "LATEST":
        live = [v for v in versions if readable(v, now)]
        return max(live, key=lambda v: v.number, default=None)
    return next((v for v in versions if value in v.labels["stages"]), None)


def secret_json(row: CloudSecret) -> dict[str, Any]:
    s = row.settings
    body: dict[str, Any] = {
        "id": ocid(row.id),
        "compartmentId": s["compartmentId"],
        "vaultId": row.scope,
        "keyId": s["keyId"],
        "secretName": row.name,
        "description": s["description"],
        "freeformTags": s["freeformTags"],
        "definedTags": s["definedTags"],
        "metadata": s["metadata"],
        "lifecycleState": lifecycle(row),
        "timeCreated": timestamp(row.created_at),
        "currentVersionNumber": s["current"],
        "secretRules": s["rules"]["list"],
        "isReplica": False,
        "isAutoGenerationEnabled": s["autoGenerate"],
    }
    if row.deleted_at is not None:
        body["timeOfDeletion"] = timestamp(row.purge_at)
    if s["generation"] is not None:
        body["secretGenerationContext"] = s["generation"]
    return body


def summary_json(row: CloudSecret) -> dict[str, Any]:
    full = secret_json(row)
    keys = (
        "id",
        "compartmentId",
        "vaultId",
        "keyId",
        "secretName",
        "description",
        "freeformTags",
        "definedTags",
        "lifecycleState",
        "timeCreated",
        "timeOfDeletion",
        "isReplica",
    )
    return {key: full[key] for key in keys if key in full}


def version_json(version: CloudSecretVersion, secret_id: str) -> dict[str, Any]:
    """A version without its value: the SecretVersion shape of the management API."""
    return {
        "contentType": "BASE64",
        "name": version.name,
        "secretId": secret_id,
        "stages": version.labels["stages"],
        "timeCreated": timestamp(version.created_at),
        "timeOfDeletion": version.settings.get("deleteAt"),
        "timeOfExpiry": version.settings.get("expiresAt"),
        "versionNumber": version.number,
        "isContentAutoGenerated": version.settings.get("generated", False),
    }


def bundle_version_json(version: CloudSecretVersion, secret_id: str) -> dict[str, Any]:
    """A version as the retrieval API lists it."""
    return {
        "secretId": secret_id,
        "versionNumber": version.number,
        "versionName": version.name,
        "timeCreated": timestamp(version.created_at),
        "timeOfDeletion": version.settings.get("deleteAt"),
        "timeOfExpiry": version.settings.get("expiresAt"),
        "stages": version.labels["stages"],
    }


def bundle_json(version: CloudSecretVersion, secret_id: str, plain: bytes) -> dict[str, Any]:
    """The value of a version, as base64, in the retrieval API's bundle shape."""
    return {
        **bundle_version_json(version, secret_id),
        "secretBundleContent": {
            "contentType": "BASE64",
            "content": base64.b64encode(plain).decode(),
        },
        "metadata": {},
    }
