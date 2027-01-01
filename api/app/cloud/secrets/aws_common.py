"""What Amazon's Secrets Manager operations share: parameters, names and ARNs, finding a secret,
the versions of a secret, list pages and the shape of a secret's description.

Errors are Amazon's own names. A parameter of the wrong type or length is a ValidationException;
a value that is wrong for the secret is an InvalidParameterException or InvalidRequestException.
"""

import re
import secrets
import string as chars
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth, secret_store
from app.cloud.call import Call, Refused
from app.models import CloudSecret, CloudSecretVersion

CLOUD = "amazon"
Params = dict[str, Any]
Body = dict[str, Any]
# The characters Amazon accepts in a name. Anything else is refused before it reaches the database.
NAME = re.compile(r"[A-Za-z0-9/_+=.@-]+")
TOKEN_CHARS = chars.ascii_letters + chars.digits
# Amazon keeps the 100 most recent versions and every version of the last 24 hours.
RETAIN = 100
RECENT = timedelta(hours=24)
PREVIOUS = "AWSPREVIOUS"
CURRENT = "AWSCURRENT"


@dataclass(frozen=True)
class Ask:
    """One operation's request: the call, the key that signed it, and the parsed parameters."""

    call: Call
    caller: auth.Caller
    params: Params

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def now(self) -> datetime:
        return self.call.now

    @property
    def server(self) -> str:
        return auth.server_secret(self.call.settings)


def epoch(when: datetime) -> float:
    """Amazon's JSON protocol sends times as seconds since 1970, with fractions."""
    return when.timestamp()


def unsupported(message: str) -> Refused:
    return Refused("InvalidRequestException", message)


def invalid(message: str) -> Refused:
    return Refused("InvalidParameterException", message)


def not_found() -> Refused:
    return Refused("ResourceNotFoundException", "Secrets Manager can't find the specified secret.")


def string(
    params: Params,
    key: str,
    low: int = 0,
    high: int | None = None,
    *,
    required: bool = False,
    nul_ok: bool = False,
) -> str | None:
    """A string of the allowed length. A NUL character is refused unless the value is encrypted."""
    value = params.get(key)
    if value is None:
        if required:
            raise Refused("ValidationException", f"{key} is required.")
        return None
    if not isinstance(value, str) or len(value) < low or (high is not None and len(value) > high):
        raise Refused("ValidationException", f"{key} is not a string of the allowed length.")
    if not nul_ok and "\x00" in value:
        raise invalid(f"{key} cannot hold a NUL character.")
    return value


def number(params: Params, key: str, low: int, high: int) -> int | None:
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused("ValidationException", f"{key} is outside its allowed range.")
    return value


def flag(params: Params, key: str, default: bool = False) -> bool:
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise Refused("ValidationException", f"{key} must be true or false.")
    return value


def strings(
    params: Params, key: str, low: int, high: int, item_low: int = 1, item_high: int = 256
) -> list[str] | None:
    value = params.get(key)
    if value is None:
        return None
    if not isinstance(value, list) or not low <= len(value) <= high:
        raise Refused("ValidationException", f"{key} has a number of items outside its limits.")
    for item in value:
        if not isinstance(item, str) or not item_low <= len(item) <= item_high:
            raise Refused("ValidationException", f"{key} holds an item of the wrong length.")
        if "\x00" in item:
            raise invalid(f"{key} cannot hold a NUL character.")
    return value


def reject(params: Params, keys: Sequence[str], message: str) -> None:
    """Refuses a part this server does not have, such as customer keys, when it is used."""
    if any(params.get(key) not in (None, "", [], False) for key in keys):
        raise unsupported(message)


def new_name(params: Params) -> str:
    name = string(params, "Name", 1, 512, required=True)
    assert name is not None
    if NAME.fullmatch(name) is None:
        raise invalid("Name may use only letters, digits and /_+=.@-.")
    return name


def new_suffix() -> str:
    """The six characters Amazon adds after a name in every ARN."""
    return "".join(secrets.choice(TOKEN_CHARS) for _ in range(6))


def arn(call: Call, name: str, suffix: str) -> str:
    settings = call.settings
    region, account = settings.cloud_region, settings.cloud_account_id
    return f"arn:aws:secretsmanager:{region}:{account}:secret:{name}-{suffix}"


def _split(call: Call, secret_id: str) -> tuple[str, str | None]:
    """A name, or a full or partial ARN. A full ARN also gives the six characters after the name."""
    if not secret_id.startswith("arn:"):
        return secret_id, None
    parts = secret_id.split(":", 6)
    settings = call.settings
    region_and_account = ["secretsmanager", settings.cloud_region, settings.cloud_account_id]
    if len(parts) != 7 or parts[2:5] != region_and_account or parts[5] != "secret":
        raise not_found()
    rest = parts[6]
    if len(rest) > 7 and rest[-7] == "-":
        return rest[:-7], rest[-6:]
    return rest, None


async def secret_named(ask: Ask, secret_id: str, *, lock: bool = False) -> CloudSecret:
    """The row of a secret, including one scheduled for deletion. A key is checked before the
    secret is looked up, so a key outside its prefix learns nothing about the secret."""
    name, suffix = _split(ask.call, secret_id)
    if not ask.caller.may_use_secret(name):
        raise Refused("AccessDeniedException", "This key is not allowed to use that secret.")
    if lock:
        row = await secret_store.lock(ask.session, CLOUD, "", name)
    else:
        row = await ask.session.scalar(
            select(CloudSecret).where(
                CloudSecret.cloud == CLOUD, CloudSecret.scope == "", CloudSecret.name == name
            )
        )
    if row is None or secret_store.removed(row, ask.now):
        raise not_found()
    if suffix is not None and suffix != row.settings.get("suffix"):
        raise not_found()
    return row


def live(row: CloudSecret) -> None:
    """Most operations stop while a secret is scheduled for deletion."""
    if row.deleted_at is not None:
        raise unsupported(
            "You can't perform this operation on the secret because it was marked for deletion."
        )


def stages_of(version: CloudSecretVersion) -> list[str]:
    return list(version.labels.get("stages", []))


def holder(versions: Sequence[CloudSecretVersion], stage: str) -> CloudSecretVersion | None:
    """The version that carries a stage label. A label is on at most one version."""
    return next((v for v in versions if stage in stages_of(v)), None)


def expired_versions(
    versions: Sequence[CloudSecretVersion], now: datetime
) -> list[CloudSecretVersion]:
    """Deprecated versions, which have no stage, past the last 100 and older than a day. They
    are gone: checked at every read, and removed by the next write."""
    recent = {v.id for v in versions[-RETAIN:]}
    return [
        v
        for v in versions
        if not stages_of(v) and v.id not in recent and v.created_at <= now - RECENT
    ]


def visible(versions: Sequence[CloudSecretVersion], now: datetime) -> list[CloudSecretVersion]:
    gone = set(expired_versions(versions, now))
    return [v for v in versions if v not in gone]


async def versions_by_secret(
    session: AsyncSession, rows: Sequence[CloudSecret]
) -> dict[int, list[CloudSecretVersion]]:
    """Every version of each secret, oldest first, including those about to be removed."""
    ids = [row.id for row in rows]
    grouped: dict[int, list[CloudSecretVersion]] = {i: [] for i in ids}
    if ids:
        found = await session.scalars(
            select(CloudSecretVersion)
            .where(CloudSecretVersion.secret_id.in_(ids))
            .order_by(CloudSecretVersion.secret_id, CloudSecretVersion.number)
        )
        for version in found:
            grouped[version.secret_id].append(version)
    return grouped


def secret_entry(call: Call, row: CloudSecret, versions: Sequence[CloudSecretVersion]) -> Body:
    """A secret as Describe and List show it. Parts this server does not have are left out."""
    settings = row.settings
    body: Body = {
        "ARN": arn(call, row.name, settings["suffix"]),
        "Name": row.name,
        "CreatedDate": epoch(row.created_at),
        "LastChangedDate": epoch(row.updated_at),
        "Tags": list(settings.get("tags", [])),
        "SecretVersionsToStages": {v.name: stages_of(v) for v in versions if stages_of(v)},
    }
    if "description" in settings:
        body["Description"] = settings["description"]
    if "type" in settings:
        body["Type"] = settings["type"]
    if row.deleted_at is not None:
        body["DeletedDate"] = epoch(row.deleted_at)
    return body


def page(ask: Ask, parts: tuple[object, ...], position: dict[str, Any]) -> str:
    """An opaque next token for a list. `parts` name the list, so a token for another is refused."""
    digest = secret_store.digest(ask.caller.secret_prefix, *parts)
    return secret_store.seal_page(ask.server, CLOUD, digest, position)


def page_position(ask: Ask, token: str, parts: tuple[object, ...]) -> dict[str, Any]:
    digest = secret_store.digest(ask.caller.secret_prefix, *parts)
    try:
        return secret_store.open_page(ask.server, token, CLOUD, digest)
    except secret_store.PageError:
        raise Refused("InvalidNextTokenException", "The NextToken value is invalid.") from None


async def secret_rows(session: AsyncSession) -> list[CloudSecret]:
    """Every Amazon secret, in the order they were made."""
    found = await session.scalars(
        select(CloudSecret)
        .where(CloudSecret.cloud == CLOUD, CloudSecret.scope == "")
        .order_by(CloudSecret.id)
    )
    return list(found)


def reject_keys() -> str:
    return "Customer keys are not supported by this server. Leave KmsKeyId empty."


def reject_replicas() -> str:
    return "Replicas in other regions are not supported by this server."


def reject_rotation() -> str:
    return "Rotation is not supported by this server: it has no rotation functions."


def reject_policies() -> str:
    return "Resource policies are not supported by this server."


def reject_sharing() -> str:
    return "Sharing with other accounts is not supported by this server."
