"""What the Amazon SNS operations share: the parameters of a call, the ARNs of topics and
subscriptions, and the checks that a key may use a name."""

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, false, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.config import Settings

CLOUD = "amazon"
PAGE = 100
MAX_ARN = 1011
TOPIC_NAME = re.compile(r"[A-Za-z0-9_-]{1,251}\.fifo|[A-Za-z0-9_-]{1,256}")
NUMBER = re.compile(r"[0-9]{1,18}")


@dataclass(frozen=True)
class Ask:
    """One operation's call. `caller` is None for a link in a message, which no key signs."""

    call: Call
    caller: Caller | None
    params: dict[str, Any]

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def settings(self) -> Settings:
        return self.call.settings

    @property
    def now(self) -> datetime:
        return self.call.now


def invalid(message: str) -> Refused:
    return Refused("InvalidParameter", message, 400)


def not_found(what: str) -> Refused:
    return Refused("NotFound", f"The {what} does not exist.", 404)


def optional(params: dict[str, Any], name: str) -> str | None:
    value = params.get(name)
    if value is None:
        return None
    if not isinstance(value, str):
        raise invalid(f"{name} must be text.")
    return value


def required(params: dict[str, Any], name: str) -> str:
    value = optional(params, name)
    if not value:
        raise invalid(f"The parameter {name} is required.")
    return value


def flag(params: dict[str, Any], name: str) -> bool:
    value = optional(params, name)
    if value is None:
        return False
    if value not in ("true", "false"):
        raise invalid(f"{name} must be true or false.")
    return value == "true"


def mapping(params: dict[str, Any], name: str) -> dict[str, Any]:
    value = params.get(name, {})
    if not isinstance(value, dict):
        raise invalid(f"{name} must be a map.")
    return value


def listing(params: dict[str, Any], name: str) -> list[Any]:
    value = params.get(name, [])
    if not isinstance(value, list):
        raise invalid(f"{name} must be a list.")
    return value


def page_token(params: dict[str, Any]) -> int:
    """The id after which a page starts: 0 for the first page. Ids are whole numbers."""
    text = optional(params, "NextToken")
    if text is None:
        return 0
    if not NUMBER.fullmatch(text):
        raise invalid("NextToken is not valid.")
    return int(text)


def json_object(raw: str, what: str) -> dict[str, Any]:
    try:
        data: object = json.loads(raw)
    except (ValueError, RecursionError):
        raise invalid(f"{what} is not JSON.") from None
    if not isinstance(data, dict):
        raise invalid(f"{what} must be a JSON object.")
    return data


def _local(settings: Settings, arn: str) -> str:
    """What follows this server's account and Region in an ARN. Another one is not found."""
    prefix = f"arn:aws:sns:{settings.cloud_region}:{settings.cloud_account_id}:"
    if len(arn) > MAX_ARN or not arn.startswith(prefix):
        raise not_found("topic")
    return arn[len(prefix) :]


def topic_arn(settings: Settings, name: str) -> str:
    return f"arn:aws:sns:{settings.cloud_region}:{settings.cloud_account_id}:{name}"


def topic_name(settings: Settings, arn: str) -> str:
    name = _local(settings, arn)
    if not TOPIC_NAME.fullmatch(name):
        raise not_found("topic")
    return name


def subscription_arn(settings: Settings, name: str, sub_id: int) -> str:
    return f"{topic_arn(settings, name)}:{sub_id}"


def subscription_key(settings: Settings, arn: str) -> tuple[str, int]:
    name, sep, number = _local(settings, arn).rpartition(":")
    if not sep or not TOPIC_NAME.fullmatch(name) or not NUMBER.fullmatch(number):
        raise not_found("subscription")
    return name, int(number)


def check(caller: Caller | None, name: str) -> None:
    """Refuses a name the key may not use. A link in a message is not a key, so it passes."""
    if caller is not None and not caller.may_use_queue(name):
        raise Refused("AuthorizationError", f"This access key may not use {name}.", 403)


def visible(caller: Caller | None, column: Any) -> ColumnElement[bool]:
    """The rows whose name the key may see. A key with no prefix sees none."""
    if caller is None or caller.queue_prefix == "":
        return true()
    if caller.queue_prefix is None:
        return false()
    return column.startswith(caller.queue_prefix, autoescape=True)


def stamp(when: datetime) -> str:
    """UTC with milliseconds, as SNS writes its timestamps."""
    return when.strftime("%Y-%m-%dT%H:%M:%S.") + f"{when.microsecond // 1000:03d}Z"
