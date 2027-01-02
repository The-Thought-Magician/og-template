"""What the RDS and ElastiCache operations share: the call, names and ARNs, which instances a key
may
see, paging, the sealed passwords, tags, and the checks every create or change makes.

A key sees only the names that start with its `--sql` prefix. For another key's name, the answer
is the same as for a name that does not exist, so a key cannot tell them apart.
"""

import base64
import binascii
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, TypeVar

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.sql import box
from app.cloud.sql.amazon_engines import free_port
from app.cloud.sql.amazon_query import Params
from app.cloud.sql.amazon_xml import Many
from app.cloud.sql.settings_sql_amazon import SqlSettings, sql_settings
from app.cloud.sql.tables_sql_amazon import CloudSqlInstance
from app.config import Settings

MAX_RECORDS = 100
MIN_RECORDS = 20
PASSWORD = re.compile(r"[^/\"@ \x00]{8,128}")
# Amazon's own names for the sizes of the two kinds, used in its errors.
KIND_SERVICE = {"rds": "rds", "elasticache": "elasticache"}
KIND_TYPE = {"rds": "db", "elasticache": "cluster"}


@dataclass(frozen=True)
class Ask:
    """One operation's call: the request, the key that signed it, its parameters, and the kind
    (`rds` or `elasticache`) the call was sent to."""

    call: Call
    caller: auth.Caller
    params: Params
    kind: str

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def settings(self) -> Settings:
        return self.call.settings

    @property
    def sql(self) -> SqlSettings:
        """This part's own settings (the CLOUD_SQL_* names)."""
        return sql_settings()

    @property
    def now(self) -> datetime:
        return self.call.now

    def arn(self, resource: str, name: str) -> str:
        service = KIND_SERVICE[self.kind]
        region, account = self.settings.cloud_region, self.settings.cloud_account_id
        return f"arn:aws:{service}:{region}:{account}:{resource}:{name}"


def may_use(ask: Ask, name: str) -> bool:
    prefix = ask.caller.sql_prefix
    return prefix is not None and name.startswith(prefix)


def not_found(ask: Ask, name: str) -> Refused:
    if ask.kind == "rds":
        return Refused("DBInstanceNotFound", f"DBInstance {name} not found.", 404)
    return Refused("CacheClusterNotFound", f"Cache cluster {name} not found.", 404)


def denied() -> Refused:
    return Refused("AccessDenied", "This key may not use that name.", 403)


async def instance(ask: Ask, name: str) -> CloudSqlInstance:
    """The instance of this kind with this name, if the key may see it; else the not-found error."""
    row = await ask.session.scalar(
        select(CloudSqlInstance).where(
            CloudSqlInstance.kind == ask.kind, CloudSqlInstance.name == name
        )
    )
    if row is None or not may_use(ask, name):
        raise not_found(ask, name)
    return row


async def visible_instances(ask: Ask) -> list[CloudSqlInstance]:
    """The instances of this kind that the key may see, by name."""
    prefix = ask.caller.sql_prefix
    if prefix is None:
        return []
    rows = await ask.session.scalars(
        select(CloudSqlInstance)
        .where(CloudSqlInstance.kind == ask.kind, CloudSqlInstance.name.startswith(prefix))
        .order_by(CloudSqlInstance.name)
    )
    return list(rows)


async def check_capacity(ask: Ask) -> None:
    """The most instances of both kinds together. Past it, the create is refused."""
    await box.capacity_lock(ask.session, "amazon")
    total = await ask.session.scalar(select(func.count()).select_from(CloudSqlInstance))
    if (total or 0) >= ask.sql.cloud_sql_max_instances:
        if ask.kind == "rds":
            raise Refused("InstanceQuotaExceeded", "The database instance quota is reached.", 400)
        raise Refused("ClusterQuotaForCustomerExceeded", "The cache cluster quota is reached.", 400)


def need_key(ask: Ask, name: str) -> None:
    """A create needs a name under the key's prefix; a key with no prefix may create nothing."""
    if not may_use(ask, name):
        raise denied()


def password(value: str | None) -> str | None:
    """Amazon's rule for a master password: 8 to 128 characters, none of / " @ or NUL."""
    if value is None:
        return None
    if PASSWORD.fullmatch(value) is None:
        raise Refused(
            "InvalidParameterValue",
            'The password must be 8 to 128 characters and must not contain / " @ or a space.',
            400,
        )
    return value


def seal(ask: Ask, plain: str) -> str:
    """Encrypts a password with CLOUD_SECRET, as the access keys are encrypted."""
    return auth.box(auth.server_secret(ask.settings)).encrypt(plain.encode()).decode()


def unseal(ask: Ask, sealed: str) -> str:
    return auth.box(auth.server_secret(ask.settings)).decrypt(sealed.encode()).decode()


T = TypeVar("T")


def page[T](rows: list[T], name_of: Any, params: Params) -> tuple[list[T], str | None]:
    """One page by name. The marker is the last name of the page, base64 encoded, so a client
    never sees the row id. MaxRecords is 20 to 100 and defaults to 100."""
    limit = params.integer("MaxRecords", MIN_RECORDS, MAX_RECORDS) or MAX_RECORDS
    start = ""
    marker = params.text("Marker")
    if marker:
        try:
            start = base64.urlsafe_b64decode(marker.encode()).decode()
        except (binascii.Error, UnicodeDecodeError, ValueError):
            raise Refused("InvalidParameterValue", "Marker is not valid.", 400) from None
    after = [row for row in rows if name_of(row) > start]
    chunk = after[:limit]
    next_marker = None
    if len(after) > limit and chunk:
        next_marker = base64.urlsafe_b64encode(name_of(chunk[-1]).encode()).decode()
    return chunk, next_marker


def tag_list(tags: dict[str, str]) -> Many:
    return Many("TagList", "Tag", [{"Key": key, "Value": value} for key, value in tags.items()])


def endpoint(host_port: int) -> dict[str, Any]:
    """The address a client uses. It is always 127.0.0.1, with the port of this instance."""
    return {"Address": "127.0.0.1", "Port": host_port}


async def must_be_new(ask: Ask, kind: str, name: str) -> None:
    """A create or a rename needs a name nobody has. The code is the cloud's for the kind."""
    taken = await ask.session.scalar(
        select(CloudSqlInstance.id).where(
            CloudSqlInstance.kind == kind, CloudSqlInstance.name == name
        )
    )
    if taken is None:
        return
    if kind == "rds":
        raise Refused("DBInstanceAlreadyExists", f"DBInstance {name} already exists.", 400)
    raise Refused("CacheClusterAlreadyExists", f"Cache cluster {name} already exists.", 400)


async def used_ports(session: AsyncSession) -> set[int]:
    return set(await session.scalars(select(CloudSqlInstance.port)))


def port_for(ask: Ask, asked: int | None, used: set[int], kind: str) -> int:
    """The port a new instance listens on: the one asked for, if it is free in this server's range,
    else the first free one in the range."""
    low, high = ask.sql.cloud_sql_port_from, ask.sql.cloud_sql_port_to
    if asked is None:
        return free_port(low, high, used, kind)
    if not low <= asked <= high or asked in used:
        raise Refused(
            "InvalidParameterValue",
            f"Port {asked} is not free in this server's range {low} to {high}.",
            400,
        )
    return asked


def require_status(row: CloudSqlInstance, *allowed: str) -> None:
    if row.status not in allowed:
        raise Refused(
            "InvalidDBInstanceState" if row.kind == "rds" else "InvalidCacheClusterState",
            f"The instance is {row.status}; this call needs it to be {' or '.join(allowed)}.",
            400,
        )
