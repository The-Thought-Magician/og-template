"""What the Oracle network handlers share: the switch of each service, the tenancy that owns a row,
the lookups that answer "not found" the way Oracle does, the pages, the work request that each
change leaves, and the refusals for what this server does not build.

A refusal is a `Refused` with Oracle's error code and one plain sentence. A field that a client
sends and that we do not act on is refused, never kept and ignored."""

import re
from collections.abc import Callable, Iterable
from typing import Any, Literal, TypeVar, overload

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network.settings_oracle import oracle_network_settings
from app.cloud.network.tables_oracle import (
    NetworkOracleBalancer,
    NetworkOracleCertificate,
    NetworkOracleDeployment,
    NetworkOracleGateway,
    NetworkOracleWork,
    NetworkOracleZone,
)
from app.cloud.topics.oracle_shape import (
    Req,
    invalid,
    limit_of,
    new_id,
    not_found,
    page,
    stamp,
    unsupported,
)

T = TypeVar("T")
# OCI display names and the names of sub-resources: letters, digits, dots, hyphens, underscores.
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,254}$")
# A zone name or a record name as typed: labels of letters, digits, hyphens and underscores.
DOMAIN_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,253}$")
Doc = dict[str, Any]


def switched_on(flag: str, env: str) -> None:
    """Refuses the call when its service is switched off. `flag` is the setting's name and `env`
    the variable the owner sets to turn it on."""
    if not getattr(oracle_network_settings(), flag):
        raise invalid(f"This service is off on this server: set {env}=true to turn it on.")


def not_built(what: str) -> Any:
    return unsupported(what)


def refuse_fields(body: dict[str, Any], names: Iterable[str], sentence: str) -> None:
    """A field we do not act on is refused when the client sends something in it."""
    for name in names:
        if body.get(name) not in (None, "", [], {}, False):
            raise not_built(sentence)


@overload
def display_name(body: dict[str, Any], *, required: Literal[True]) -> str: ...
@overload
def display_name(body: dict[str, Any], *, required: Literal[False]) -> str | None: ...
def display_name(body: dict[str, Any], *, required: bool) -> str | None:
    value = body.get("displayName")
    if value is None:
        if required:
            raise invalid("A displayName is needed.")
        return None
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise invalid("The displayName must start with a letter or a digit and hold no spaces.")
    return value


def sub_name(body: dict[str, Any], field: str) -> str:
    """The name of a listener, hostname or backend set. It is a part of its address, so a slash or
    a space would make it impossible to read, change or delete by that address."""
    value = body.get(field)
    if not isinstance(value, str) or not NAME.fullmatch(value):
        raise invalid(f"The {field} must start with a letter or a digit and hold no spaces.")
    return value


def may(who: Any, name: object) -> bool:
    """Whether the key may use a named object, by the name prefix it was made with, as the other
    clouds do. A key with no prefix may use nothing here; an empty prefix means every name."""
    prefix = getattr(who, "network_prefix", None)
    return isinstance(name, str) and prefix is not None and name.startswith(prefix)


def refuse_outside(who: Any, name: object) -> None:
    """A name outside the key's prefix is refused as a missing resource, as Oracle hides them."""
    if not may(who, name):
        raise not_found()


async def visible(session: AsyncSession, who: Any, row: Any) -> bool:
    """Whether the key sees a row: a work request only with every name, a deployment by the name
    of its gateway, and the other resources by their own names."""
    if isinstance(row, NetworkOracleWork):
        return getattr(who, "network_prefix", None) == ""
    if isinstance(row, NetworkOracleDeployment):
        gateway = await session.get(NetworkOracleGateway, row.gateway_id)
        return gateway is not None and may(who, gateway.doc.get("displayName"))
    if isinstance(row, NetworkOracleGateway):
        return may(who, row.doc.get("displayName"))
    if isinstance(row, NetworkOracleBalancer | NetworkOracleCertificate | NetworkOracleZone):
        return may(who, row.name)
    return False


async def find(session: AsyncSession, model: Any, tenancy: str, key: str, who: Any) -> Any:
    """The row of this tenancy with this key that the key may see, or the "not found" of Oracle."""
    row = await session.get(model, key)
    if row is None or row.tenancy != tenancy or not await visible(session, who, row):
        raise not_found()
    return row


async def find_locked(session: AsyncSession, model: Any, tenancy: str, key: str, who: Any) -> Any:
    """As `find`, with a row lock: two changes of one resource run one after the other."""
    row = (
        await session.execute(select(model).where(model.id == key).with_for_update())
    ).scalar_one_or_none()
    if row is None or row.tenancy != tenancy or not await visible(session, who, row):
        raise not_found()
    return row


def page_of[T](
    req: Req, items: list[T], key: Callable[[T], str], default: int = 100
) -> tuple[list[T], dict[str, str]]:
    """The page after the token, sorted by key, and the next-page header when more are left."""
    after = req.query.get("page", "")
    ordered = sorted((item for item in items if key(item) > after), key=key)
    return page(ordered, key, limit_of(req, default))


async def work(session: AsyncSession, req: Req, operation: str, resource_id: str) -> str:
    """Writes the work request that a change leaves. The change is done when this is written."""
    work_id = new_id("networkworkrequest")
    session.add(
        NetworkOracleWork(
            id=work_id,
            tenancy=req.scope,
            operation=operation,
            resource_id=resource_id,
            status="SUCCEEDED",
            doc={"logs": [], "errors": [], "timeAccepted": stamp(req.now)},
        )
    )
    await session.flush()
    return work_id


def text_list(value: object, name: str, high: int) -> list[str]:
    """A list of short strings, as Oracle sends its lists of names and addresses."""
    if value is None:
        return []
    if not isinstance(value, list) or len(value) > high:
        raise invalid(f"The {name} must be a list of at most {high} items.")
    if not all(isinstance(item, str) and item for item in value):
        raise invalid(f"Each item of {name} must be a text.")
    return list(value)
