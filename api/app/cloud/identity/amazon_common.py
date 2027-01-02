"""What the Amazon Cognito handlers share: the parameters of a call, the refusals in Cognito's
words, new ids, the ownership check of an admin call, the password policy and the page tokens.

Handlers read parameters only through the helpers here, so a wrong type is refused the same way
everywhere. A refusal is a `Refused` with Cognito's error name and a plain sentence.
"""

import hashlib
import secrets
import string
import unicodedata
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import tokens
from app.cloud.auth import Caller, server_secret
from app.cloud.call import Call, Refused
from app.cloud.identity.tables_amazon import CognitoClient, CognitoPool, CognitoUser
from app.config import Settings

Params = dict[str, Any]
# The largest page a list call gives back.
MAX_PAGE = 60
PAGE_CLOUD = "identity-amazon-page"
POOL_ALPHABET = string.ascii_letters + string.digits
CLIENT_ALPHABET = string.ascii_lowercase + string.digits
DEFAULT_POLICY: Params = {
    "MinimumLength": 8,
    "RequireUppercase": True,
    "RequireLowercase": True,
    "RequireNumbers": True,
    "RequireSymbols": True,
    "TemporaryPasswordValidityDays": 7,
}


@dataclass(frozen=True)
class Ask:
    """One call: the transaction it runs in, the signed-in caller if the call was signed, and
    its parameters as the JSON body gave them."""

    call: Call
    caller: Caller | None
    params: Params

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def now(self) -> datetime:
        return self.call.now


def invalid(message: str) -> Refused:
    return Refused("InvalidParameterException", message, 400)


def not_found(what: str) -> Refused:
    return Refused("ResourceNotFoundException", f"{what} does not exist.", 400)


def _present(params: Params, name: str) -> Any:
    return params.get(name)


def required(params: Params, name: str) -> str:
    value = _present(params, name)
    if not isinstance(value, str) or not value:
        raise invalid(f"{name} is required, as a text value.")
    return value


def optional(params: Params, name: str) -> str | None:
    value = _present(params, name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid(f"{name} must be text.")
    return value


def flag(params: Params, name: str, default: bool = False) -> bool:
    value = _present(params, name)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise invalid(f"{name} must be true or false.")
    return value


def whole(params: Params, name: str, low: int, high: int) -> int | None:
    value = _present(params, name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid(f"{name} must be a whole number from {low} to {high}.")
    return value


def mapping(params: Params, name: str) -> dict[str, str]:
    value = _present(params, name)
    if value is None:
        return {}
    if not isinstance(value, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in value.items()
    ):
        raise invalid(f"{name} must map text to text.")
    return dict(value)


def listing(params: Params, name: str) -> list[Any]:
    value = _present(params, name)
    if value is None:
        return []
    if not isinstance(value, list):
        raise invalid(f"{name} must be a list.")
    return value


def strings(params: Params, name: str) -> list[str]:
    values = listing(params, name)
    if not all(isinstance(item, str) for item in values):
        raise invalid(f"{name} must be a list of text.")
    return values


def attributes(params: Params, name: str) -> dict[str, str]:
    """A list of {Name, Value} as the cloud sends attributes, turned into one dictionary."""
    out: dict[str, str] = {}
    for item in listing(params, name):
        if not isinstance(item, dict):
            raise invalid(f"{name} must be a list of Name and Value pairs.")
        attr, value = item.get("Name"), item.get("Value", "")
        if not isinstance(attr, str) or not attr or not isinstance(value, str):
            raise invalid(f"{name} needs a Name and a text Value for each attribute.")
        if attr in out:
            raise invalid(f"The attribute {attr} is given twice.")
        out[attr] = value
    return out


def as_list(values: dict[str, str]) -> list[dict[str, str]]:
    return [{"Name": name, "Value": value} for name, value in values.items()]


def epoch(when: datetime | None) -> float | None:
    """A time as the JSON protocol gives it: seconds since the epoch."""
    return None if when is None else when.timestamp()


def issuer(region: str, pool_id: str) -> str:
    return f"https://cognito-idp.{region}.amazonaws.com/{pool_id}"


def pool_arn(settings: Settings, pool_id: str) -> str:
    account, region = settings.cloud_account_id, settings.cloud_region
    return f"arn:aws:cognito-idp:{region}:{account}:userpool/{pool_id}"


def new_pool_id(region: str) -> str:
    return f"{region}_{''.join(secrets.choice(POOL_ALPHABET) for _ in range(9))}"


def new_client_id() -> str:
    return "".join(secrets.choice(CLIENT_ALPHABET) for _ in range(26))


def new_sub() -> str:
    return str(uuid.uuid4())


def new_identity_id(region: str) -> str:
    return f"{region}:{uuid.uuid4()}"


def valid_username(name: str) -> str:
    """Letters, marks, symbols, numbers and punctuation, up to 128, as UsernameType allows."""
    allowed = all(unicodedata.category(ch)[0] in "LMSNP" for ch in name)
    if not name or len(name) > 128 or not allowed:
        raise invalid("Username has a character that is not allowed, or is too long.")
    return name


def owned(caller: Caller | None, owner: str, name: str, what: str) -> None:
    """An admin call sees only what its own key made, and only names under its prefix. Anything
    else is reported as not existing, so that another key's pool cannot be found."""
    if caller is None:
        return
    if caller.key_id != owner or not caller.may_use_identity(name):
        raise not_found(what)


def check_password(policy: Params, password: str) -> None:
    """Refuses a password that breaks the pool's policy; Cognito's defaults fill the rest."""
    rules = DEFAULT_POLICY | policy
    problems = []
    if len(password) < int(rules["MinimumLength"]):
        problems.append(f"at least {rules['MinimumLength']} characters")
    checks = [
        ("RequireUppercase", str.isupper, "an uppercase letter"),
        ("RequireLowercase", str.islower, "a lowercase letter"),
        ("RequireNumbers", str.isdigit, "a number"),
        ("RequireSymbols", lambda ch: not ch.isalnum() and not ch.isspace(), "a symbol"),
    ]
    for rule, test, words in checks:
        if rules[rule] and not any(test(ch) for ch in password):
            problems.append(words)
    if problems:
        raise Refused(
            "InvalidPasswordException",
            "Password did not conform with policy: Password must have " + ", ".join(problems),
            400,
        )


async def pool_of(session: AsyncSession, pool_id: str) -> CognitoPool:
    pool = await session.get(CognitoPool, pool_id)
    if pool is None:
        raise not_found(f"User pool {pool_id}")
    return pool


async def client_of(session: AsyncSession, pool_id: str, client_id: str) -> CognitoClient:
    client = await session.get(CognitoClient, client_id)
    if client is None or client.pool_id != pool_id:
        raise not_found(f"User pool client {client_id}")
    return client


async def user_of(session: AsyncSession, pool: CognitoPool, name: str) -> CognitoUser | None:
    """The user by username; when the pool signs in by email, by that email too. No lock is
    taken here, so a wrong try can be kept in its own transaction (see keep_failure)."""
    found = await session.scalar(
        select(CognitoUser).where(CognitoUser.pool_id == pool.id, CognitoUser.username == name)
    )
    if found is not None or "email" not in pool.config.get("UsernameAttributes", []):
        return found
    return await session.scalar(
        select(CognitoUser).where(
            CognitoUser.pool_id == pool.id,
            # Stored emails may have any case; the sign-in name is compared in lower case.
            func.lower(CognitoUser.attributes["email"].astext) == name.lower(),
        )
    )


async def keep_failure(call: Call, update: Callable[[AsyncSession], Awaitable[None]]) -> None:
    """Keeps a count of a wrong try. A refusal undoes the call's own transaction, so the count
    is written in a second one, which the handler then leaves by raising its refusal.

    The handler must not hold a lock on that row in its own transaction, or the two would wait on
    each other; the lookups of the user and the code take none."""
    if call.sessions is None:
        raise ValueError("The serve function must pass sessions.")
    async with call.sessions.begin() as session:
        await update(session)


async def lock_pool_count(session: AsyncSession, owner: str, kind: str) -> None:
    """A transaction lock on one key's count of pools. Two makes then cannot both count below the
    limit: the second waits for the first to commit, and counts that pool too."""
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"identity-amazon-limit:{kind}:{owner}"},
    )


def digest_key(settings: Settings) -> bytes:
    """The key that turns a code into its HMAC. It comes from CLOUD_SECRET and is not stored."""
    return hashlib.sha256(b"identity amazon codes|" + server_secret(settings).encode()).digest()


def page_in(call: Call, token: object, scope: str) -> int:
    """The offset a page token names. A token is signed, and only for the list it came from."""
    if token is None or token == "":
        return 0
    if not isinstance(token, str):
        raise invalid("NextToken is not valid.")
    try:
        claims = tokens.check(server_secret(call.settings), token, PAGE_CLOUD, call.now)
    except tokens.TokenError:
        raise invalid("NextToken is not valid.") from None
    offset = claims.get("offset")
    if claims.get("scope") != scope or not isinstance(offset, int) or offset < 0:
        raise invalid("NextToken is not valid for this list.")
    return offset


def page_out(call: Call, scope: str, offset: int) -> str:
    claims = {"offset": offset, "scope": scope}
    return tokens.issue(server_secret(call.settings), PAGE_CLOUD, claims, call.now)


async def add_new(session: AsyncSession, row: object, taken: Refused | None) -> None:
    """Adds a row that must not exist yet. Two calls may race: the unique constraint decides, and
    the one that loses gets `taken`, or, when `taken` is None, nothing (the row was wanted anyway).
    A savepoint keeps the call's transaction usable after the constraint fails."""
    try:
        async with session.begin_nested():
            session.add(row)
    except IntegrityError:
        if taken is None:
            return
        raise Refused(taken.code, taken.message, taken.status) from None
