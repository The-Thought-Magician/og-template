"""What Amazon's container calls (ECS) and virtual machine calls (EC2) share: the ask, the driver,
the parameters, the ARNs and ids, and the refusals.

Errors are Amazon's own names. A part this machine does not have is refused with
UnsupportedFeatureException and a plain sentence, never accepted and left out.
"""

from __future__ import annotations

import re
import secrets
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.containers import ContainerDriver, ContainerSettings

Params = dict[str, Any]
Body = dict[str, Any]
OFF = "Containers are off on this machine: set CLOUD_RUN_CONTAINERS=true to use them."
DEFAULT_CLUSTER = "default"
# ECS names: letters, digits, dashes and underscores, up to 255 characters.
ECS_NAME = re.compile(r"[A-Za-z0-9_-]{1,255}")
# The most items one list call returns, as the cloud's own cap.
MAX_LISTED = 100

_DRIVER: ContainerDriver | None = None


def use_driver(driver: ContainerDriver | None) -> None:
    """Sets the driver the calls use. The server's start-up or a test sets it; None makes a new one
    on the next call."""
    global _DRIVER
    _DRIVER = driver


def current_driver() -> ContainerDriver:
    """One driver for the process, so the totals are kept under one lock. Creating it touches no
    socket."""
    global _DRIVER
    if _DRIVER is None:
        _DRIVER = ContainerDriver(ContainerSettings())
    return _DRIVER


async def close_driver() -> None:
    """Closes the driver's socket client at shut-down, if a call made one."""
    global _DRIVER
    if _DRIVER is not None:
        await _DRIVER.aclose()
        _DRIVER = None


@dataclass(frozen=True)
class Ask:
    """One operation's call: the request, the key that signed it, the parsed parameters and the
    driver."""

    call: Call
    caller: auth.Caller
    params: Params
    driver: ContainerDriver

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def now(self) -> datetime:
        return self.call.now

    @property
    def settings(self) -> Any:
        return self.call.settings

    @property
    def containers_on(self) -> bool:
        return self.driver.settings.cloud_run_containers


def require_containers(ask: Ask) -> None:
    """Refuses, before any socket is touched, when containers are off."""
    if not ask.containers_on:
        raise Refused("UnsupportedFeatureException", OFF)


def may(caller: auth.Caller, name: str) -> bool:
    """A key may use a name only under its own prefix. No prefix means no names at all."""
    prefix = caller.container_prefix
    return prefix is not None and name.startswith(prefix)


def epoch(when: datetime | None) -> float | None:
    """Amazon's JSON protocol sends times as seconds since 1970, with fractions."""
    return None if when is None else when.timestamp()


def new_hex(length: int) -> str:
    """Random lower-case hex of the given length: 32 for a task id, 17 for a virtual machine id."""
    return secrets.token_hex((length + 1) // 2)[:length]


def region_account(settings: Any) -> tuple[str, str]:
    return str(settings.cloud_region), str(settings.cloud_account_id)


def ecs_arn(settings: Any, kind: str, path: str) -> str:
    region, account = region_account(settings)
    return f"arn:aws:ecs:{region}:{account}:{kind}/{path}"


def split_arn(settings: Any, value: str) -> tuple[str | None, str]:
    """An ECS ARN of this machine, as (kind, path). A plain name is (None, name)."""
    if not value.startswith("arn:"):
        return None, value
    region, account = region_account(settings)
    parts = value.split(":", 5)
    if len(parts) != 6 or parts[1:5] != ["aws", "ecs", region, account] or "/" not in parts[5]:
        raise Refused("InvalidParameterException", "That ARN is not one of this machine's ARNs.")
    kind, _, path = parts[5].partition("/")
    return kind, path


def text_of(
    params: Params, key: str, low: int = 1, high: int = 255, *, required: bool = False
) -> str | None:
    """A string of the allowed length. A NUL character is refused."""
    value = params.get(key)
    if value is None:
        if required:
            raise Refused("InvalidParameterException", f"{key} is required.")
        return None
    if not isinstance(value, str) or not low <= len(value) <= high or "\x00" in value:
        raise Refused("InvalidParameterException", f"{key} is not text of the allowed length.")
    return value


def int_of(params: Params, key: str, low: int, high: int) -> int | None:
    value = params.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused(
            "InvalidParameterException", f"{key} must be a whole number from {low} to {high}."
        )
    return value


def bool_of(params: Params, key: str, default: bool = False) -> bool:
    value = params.get(key, default)
    if not isinstance(value, bool):
        raise Refused("InvalidParameterException", f"{key} must be true or false.")
    return value


def page_of(params: Params, key: str = "maxResults") -> tuple[int, int]:
    """The page size and the offset the next token names. The token is a plain decimal number."""
    size = int_of(params, key, 1, MAX_LISTED) or MAX_LISTED
    token = params.get("nextToken")
    if token is None or token == "":
        return size, 0
    if not isinstance(token, str) or not token.isdigit() or len(token) > 9:
        raise Refused("InvalidParameterException", "nextToken is not one this machine gave.")
    return size, int(token)


def next_token(offset: int, size: int, total: int) -> str | None:
    """The token of the next page, or None when the list is done."""
    return str(offset + size) if offset + size < total else None


def refuse_fields(params: Params, allowed: Iterable[str]) -> None:
    """Every field must be one this machine serves. A field it does not serve is refused, even if it
    is empty."""
    known = set(allowed)
    for key, value in params.items():
        if key not in known and value not in (None, False, "", [], {}):
            raise Refused("UnsupportedFeatureException", f"{key} is not served on this machine.")


def only_tags(params: Params) -> None:
    """A describe call may ask for tags only: the other parts of `include` are not kept on this
    machine."""
    for value in params.get("include") or []:
        if value != "TAGS":
            raise Refused(
                "UnsupportedFeatureException",
                "That include value is not served on this machine: only TAGS is.",
            )


def refuse_set(params: Params, keys: Iterable[str], why: str) -> None:
    """A part of the call that cannot work here, refused when it is used."""
    for key in keys:
        if params.get(key) not in (None, False, "", [], {}):
            raise Refused(
                "UnsupportedFeatureException", f"{key} is not served on this machine: {why}"
            )
