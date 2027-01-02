"""What the Lambda and CodeBuild calls share: names and ARNs, the request parameters, refusals and
answers.

Errors are the cloud's own names and status codes. A parameter of the wrong kind is an
InvalidParameterValueException, and a name the key may not use is an AccessDeniedException.
"""

import base64
import functools
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any
from urllib.parse import unquote

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute.access import may_use
from app.cloud.compute.settings_compute import ComputeSettings

# Lambda's names: 1 to 64 letters, digits, dashes and underscores. A qualifier is $LATEST, a number
# or an alias.
FUNCTION_NAME = re.compile(r"[a-zA-Z0-9_-]{1,64}")
QUALIFIER = re.compile(r"(\$LATEST|[0-9]+|[a-zA-Z0-9_-]{1,128})")
ALIAS_NAME = re.compile(r"(?!^[0-9]+$)[a-zA-Z0-9_-]{1,128}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
ROLE_ARN = re.compile(r"arn:(aws[a-zA-Z-]*)?:iam::\d{12}:role/?[a-zA-Z_0-9+=,.@\-_/]+")
HANDLER = re.compile(r"[^\s]{1,128}")
# The ARN of one function, with an optional qualifier, in this machine's region and account.
FUNCTION_ARN = re.compile(
    r"arn:aws:lambda:([a-z0-9-]+):(\d{12}):function:([a-zA-Z0-9_-]{1,64})(?::(\$LATEST|[a-zA-Z0-9_$-]{1,128}))?"
)
MAX_TAGS = 50
MAX_ENV_BYTES = 4096
# Lambda's limits on a function's disk and memory, in MB.
EPHEMERAL_MIN, EPHEMERAL_MAX = 512, 10240
MEMORY_MIN = 128
TIMEOUT_MIN, TIMEOUT_MAX = 1, 900


@dataclass(frozen=True)
class Ask:
    """One call: the cloud's call, the key that signed it, and its parameters from the path, query
    and body."""

    call: Call
    caller: Caller
    path: dict[str, str] = field(default_factory=dict)
    query: dict[str, str] = field(default_factory=dict)
    params: dict[str, Any] = field(default_factory=dict)
    headers: Mapping[str, str] = field(default_factory=dict)
    # The body as sent. An invocation's payload is the body itself, not JSON.
    body: bytes = b""
    # Every value of each query name, for a list such as TagKeys.
    lists: dict[str, list[str]] = field(default_factory=dict)

    @property
    def settings(self) -> ComputeSettings:
        return compute_settings()

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def region(self) -> str:
        return self.call.settings.cloud_region

    @property
    def now(self) -> datetime:
        return self.call.now


@dataclass(frozen=True)
class Reply:
    """An answer: a JSON object, or raw bytes for an invocation's payload, with its headers."""

    status: int = 200
    body: dict[str, Any] | None = None
    raw: bytes | None = None
    headers: dict[str, str] = field(default_factory=dict)


@functools.lru_cache(maxsize=1)
def _default_settings() -> ComputeSettings:
    return ComputeSettings()


_override: ComputeSettings | None = None


def compute_settings() -> ComputeSettings:
    """The settings of the compute part. Read once from the environment; tests may set another."""
    return _override if _override is not None else _default_settings()


def use_settings(settings: ComputeSettings | None) -> None:
    """Replaces the settings for tests. None goes back to the environment."""
    global _override
    _override = settings


def invalid(message: str) -> Refused:
    return Refused("InvalidParameterValueException", message, 400)


def not_found(message: str) -> Refused:
    return Refused("ResourceNotFoundException", message, 404)


def conflict(message: str) -> Refused:
    return Refused("ResourceConflictException", message, 409)


def precondition(message: str) -> Refused:
    return Refused("PreconditionFailedException", message, 412)


def denied(message: str) -> Refused:
    return Refused("AccessDeniedException", message, 403)


def busy(message: str) -> Refused:
    return Refused("TooManyRequestsException", message, 429)


def too_large(message: str) -> Refused:
    return Refused("RequestTooLargeException", message, 413)


def refuse_feature(what: str) -> Refused:
    """A feature this machine does not run. The cloud's own refusal, with a plain sentence."""
    return invalid(f"{what} is not served on this machine, so the call is refused.")


def json_object(raw: bytes) -> dict[str, Any]:
    """The body as a JSON object. An empty body is an empty object."""
    if not raw.strip():
        return {}
    try:
        data: object = json.loads(raw)
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise Refused(
            "InvalidRequestContentException", "The request body is not a JSON object.", 400
        )
    return data


def plain_name(value: Any) -> str:
    """A function name without an ARN or a qualifier, for calls that make a function."""
    if not isinstance(value, str) or not FUNCTION_NAME.fullmatch(value):
        raise invalid("A function name is 1 to 64 letters, digits, dashes or underscores.")
    return value


def function_ref(raw: str, region: str, account: str) -> tuple[str, str | None]:
    """A function given by name, or by ARN, with an optional qualifier: returns (name, qualifier).

    An ARN of another region or another account is a function that does not exist here.
    """
    text = unquote(raw)
    if text.startswith("arn:"):
        found = FUNCTION_ARN.fullmatch(text)
        if found is None or found.group(1) != region or found.group(2) != account:
            raise not_found(f"Function not found: {text}")
        return found.group(3), found.group(4)
    name, _, qualifier = text.partition(":")
    if not FUNCTION_NAME.fullmatch(name):
        raise invalid("The function name is not in a form this machine accepts.")
    if qualifier and not QUALIFIER.fullmatch(qualifier):
        raise invalid("The qualifier is not in a form this machine accepts.")
    return name, qualifier or None


def check_key(caller: Caller, name: str) -> None:
    """A key may use only the names its prefix allows. Other names are refused as not allowed."""
    if not may_use(caller.function_prefix, name):
        raise denied("This key may not use that function name.")


def qualifier_or_none(value: str | None) -> str | None:
    """A qualifier from the query. Empty is none, and a value that is not a qualifier is refused."""
    if not value:
        return None
    if not QUALIFIER.fullmatch(value):
        raise invalid("The qualifier is not in a form this machine accepts.")
    return value


def function_arn(
    settings: ComputeSettings, region: str, name: str, version: str | None = None
) -> str:
    arn = f"arn:aws:lambda:{region}:{settings.functions_account_id}:function:{name}"
    return f"{arn}:{version}" if version else arn


def iso(when: datetime) -> str:
    """Lambda's time text: ISO 8601 with milliseconds and +0000. The format is not confirmed by the
    model."""
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}+0000"


def b64_sha256(hex_digest: str) -> str:
    """Lambda's CodeSha256 is the base64 of the digest. The model does not say so, and it is not
    confirmed."""
    return base64.b64encode(bytes.fromhex(hex_digest)).decode("ascii") if hex_digest else ""


def string_param(
    params: Mapping[str, Any], key: str, *, low: int = 0, high: int = 10_000, required: bool = False
) -> str | None:
    """A text parameter, checked for its length. Missing and not required is None."""
    value = params.get(key)
    if value is None:
        if required:
            raise invalid(f"{key} is required.")
        return None
    if not isinstance(value, str) or not low <= len(value) <= high or "\x00" in value:
        raise invalid(f"{key} is text of {low} to {high} characters, with no NUL character.")
    return value


def int_param(params: Mapping[str, Any], key: str, low: int, high: int) -> int | None:
    """A whole number in a range. Missing is None; a boolean or text is refused."""
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise invalid(f"{key} must be a whole number from {low} to {high}.")
    return value


def env_vars(value: Any) -> dict[str, str]:
    """Environment variables as Lambda takes them, with the 4 KB limit on all of them together."""
    if value is None:
        return {}
    variables = value.get("Variables") if isinstance(value, dict) else None
    if variables is None:
        return {}
    if not isinstance(variables, dict):
        raise invalid("Environment.Variables is a map of names to text.")
    total = 0
    for key, text in variables.items():
        if not isinstance(key, str) or not ENV_NAME.fullmatch(key):
            raise invalid(
                "An environment variable name is letters, digits and underscores, not "
                "starting with a digit."
            )
        if not isinstance(text, str) or "\x00" in text:
            raise invalid("An environment variable value is text, with no NUL character.")
        total += len(key) + len(text)
    if total > MAX_ENV_BYTES:
        raise invalid("The environment variables are 4 KB at most in all.")
    return {str(k): str(v) for k, v in variables.items()}


def tags_param(value: Any) -> dict[str, str]:
    """Tags as a map, at most 50. Keys and values are checked as Lambda's pattern says."""
    if value is None:
        return {}
    if not isinstance(value, dict) or len(value) > MAX_TAGS:
        raise invalid(f"Tags are a map of at most {MAX_TAGS} entries.")
    out: dict[str, str] = {}
    for key, text in value.items():
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 128
            or not isinstance(text, str)
            or len(text) > 256
        ):
            raise invalid(
                "A tag key is 1 to 128 characters, and a tag value is 256 characters at most."
            )
        out[key] = text
    return out


def refuse_present(params: Mapping[str, Any], keys: tuple[str, ...]) -> None:
    """Refuses each of the named parameters that is set. Nothing is accepted and then ignored."""
    for key in keys:
        value = params.get(key)
        if value not in (None, {}, [], "", False):
            raise refuse_feature(f"{key}")


def page(
    items: list[Any], params: Mapping[str, str], key_of: Any, limit: int = 50
) -> tuple[list[Any], str | None]:
    """One page of a list. The marker is the key of the last item, in base64, so it is opaque."""
    text = params.get("MaxItems")
    try:
        max_items = int(text) if text else limit
    except ValueError:
        raise invalid("MaxItems is a whole number from 1 to 10000.") from None
    if not 1 <= max_items <= 10000:
        raise invalid("MaxItems is from 1 to 10000.")
    start = 0
    marker = params.get("Marker")
    if marker:
        try:
            after = base64.urlsafe_b64decode(marker.encode("ascii")).decode("utf-8")
        except (ValueError, UnicodeError):
            raise invalid("The marker is not one this machine gave.") from None
        start = next((i + 1 for i, item in enumerate(items) if key_of(item) == after), len(items))
    chunk = items[start : start + max_items]
    more = start + max_items < len(items)
    next_marker = (
        base64.urlsafe_b64encode(str(key_of(chunk[-1])).encode("utf-8")).decode("ascii")
        if more and chunk
        else None
    )
    return chunk, next_marker
