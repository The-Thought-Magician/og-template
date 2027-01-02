"""What the DynamoDB operations share: the parameters of a call, table names and ARNs, the check
that a key may use a table, and the errors of DynamoDB's own names.

A parameter of the wrong type or size is a ValidationException, as DynamoDB sends it. A table
that does not exist is a ResourceNotFoundException with DynamoDB's own sentence.
"""

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.tables_amazon import DynamoTable
from app.config import Settings

Params = dict[str, Any]
Body = dict[str, Any]
TABLE_NAME = re.compile(r"[a-zA-Z0-9_.-]+")
ARN = re.compile(r"arn:aws:dynamodb:([a-z0-9-]+):(\d{12}):table/([a-zA-Z0-9_.-]+)")
TABLE_MAX = 1024
# The last whole second of the year 9999: the latest time a call may name.
MAX_EPOCH = 253_402_300_799
# One lock for every table creation, so two creates never race on a name or on the count.
TABLES_LOCK = "dynamo-tables"


@dataclass(frozen=True)
class Ask:
    """One operation's call: the call, the key that signed it, and the parsed parameters."""

    call: Call
    caller: Caller
    params: Params

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def settings(self) -> Settings:
        return self.call.settings

    @property
    def now(self) -> datetime:
        return self.call.now

    @property
    def region(self) -> str:
        return self.settings.cloud_region

    @property
    def account(self) -> str:
        return self.settings.cloud_account_id


class Detailed(Refused):
    """A refusal that also carries members of DynamoDB's error body, such as the Item of a
    failed condition or the CancellationReasons of a canceled transaction."""

    def __init__(self, code: str, message: str, status: int, fields: dict[str, Any]) -> None:
        super().__init__(code, message, status)
        self.fields = fields


def not_found() -> Refused:
    return Refused("ResourceNotFoundException", "Requested resource not found", 400)


def access_denied() -> Refused:
    return Refused("AccessDeniedException", "Access denied.", 400)


def table_arn(ask: Ask, name: str) -> str:
    return f"arn:aws:dynamodb:{ask.region}:{ask.account}:table/{name}"


def text_param(
    params: Params,
    name: str,
    *,
    required: bool = False,
    low: int = 1,
    high: int = 1024,
    pattern: re.Pattern[str] | None = None,
) -> str | None:
    """A string parameter, checked for its size and its pattern."""
    value = params.get(name)
    if value is None:
        if required:
            raise invalid(
                f"1 validation error detected: Value null at '{name}' failed to "
                "satisfy constraint: Member must not be null"
            )
        return None
    if not isinstance(value, str):
        raise invalid(f"Start of structure or map found where not expected for {name}")
    if not low <= len(value) <= high:
        raise invalid(
            f"1 validation error detected: Value '{value}' at '{name}' failed to "
            f"satisfy constraint: Member must have length between {low} and {high}"
        )
    if pattern is not None and pattern.fullmatch(value) is None:
        raise invalid(
            f"1 validation error detected: Value '{value}' at '{name}' failed to "
            f"satisfy constraint: Member must satisfy regular expression pattern"
        )
    return value


def int_param(params: Params, name: str, low: int, high: int) -> int | None:
    value = params.get(name)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise invalid(f"Value for {name} must be an integer")
    if not low <= value <= high:
        raise invalid(
            f"1 validation error detected: Value '{value}' at '{name}' failed to "
            f"satisfy constraint: Member must have value between {low} and {high}"
        )
    return value


def bool_param(params: Params, name: str) -> bool | None:
    value = params.get(name)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise invalid(f"Value for {name} must be a boolean")
    return value


def object_param(params: Params, name: str, required: bool = False) -> dict[str, Any] | None:
    value = params.get(name)
    if value is None:
        if required:
            raise invalid(
                f"1 validation error detected: Value null at '{name}' failed to "
                "satisfy constraint: Member must not be null"
            )
        return None
    if not isinstance(value, dict):
        raise invalid(f"Start of structure or map found where not expected for {name}")
    return value


def list_param(
    params: Params, name: str, low: int, high: int, required: bool = False
) -> list[Any] | None:
    value = params.get(name)
    if value is None:
        if required:
            raise invalid(
                f"1 validation error detected: Value null at '{name}' failed to "
                "satisfy constraint: Member must not be null"
            )
        return None
    if not isinstance(value, list):
        raise invalid(f"Start of list found where not expected for {name}")
    if not low <= len(value) <= high:
        raise invalid(
            f"1 validation error detected: Value at '{name}' failed to satisfy "
            f"constraint: Member must have length between {low} and {high}"
        )
    return value


def table_name_from(ask: Ask, given: str) -> str:
    """A table name or a table ARN of this account and Region, as the name."""
    found = ARN.fullmatch(given)
    if found is None:
        if TABLE_NAME.fullmatch(given) is None or not 1 <= len(given) <= TABLE_MAX:
            raise invalid(
                f"1 validation error detected: Value '{given}' at 'tableName' failed "
                "to satisfy constraint: Member must satisfy regular expression "
                "pattern: [a-zA-Z0-9_.-]+"
            )
        return given
    if found.group(1) != ask.region or found.group(2) != ask.account:
        raise access_denied()
    return found.group(3)


def may_use(ask: Ask, name: str) -> None:
    """The key's table prefix. A key without a prefix uses no table at all."""
    if not ask.caller.may_use_table(name):
        raise access_denied()


async def table_named(ask: Ask, given: str, *, lock: bool = False) -> DynamoTable:
    """The table a call names. Refused when the key may not use it or it does not exist."""
    name = table_name_from(ask, given)
    may_use(ask, name)
    statement = select(DynamoTable).where(DynamoTable.name == name)
    if lock:
        statement = statement.with_for_update()
    table = (await ask.session.execute(statement)).scalar_one_or_none()
    if table is None:
        raise not_found()
    return table


def epoch_time(value: object) -> datetime:
    """A time as seconds since 1970, as a UTC moment. NaN, infinity, a text or a year past 9999
    is refused: json accepts NaN and Infinity, and the clock cannot hold them."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise invalid("A time is a number of seconds since 1970.")
    if not math.isfinite(value) or not 0 <= value <= MAX_EPOCH:
        raise invalid("A time is a number of seconds since 1970, between 1970 and 9999.")
    return datetime.fromtimestamp(value, UTC)


async def lock_table_creates(session: AsyncSession) -> None:
    """Holds the table-creation lock until the call ends. Creates then run one at a time, so a
    second create sees the first one's name and count, and neither fails on the unique name."""
    await session.execute(select(func.pg_advisory_xact_lock(func.hashtext(TABLES_LOCK))))
