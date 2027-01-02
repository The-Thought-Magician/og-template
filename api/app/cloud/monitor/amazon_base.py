"""What the CloudWatch handlers share: the call's context, the name rules of a key, the ARNs this
server gives, and the stored items a client only writes and reads back (dashboards, tags, policies
and the like). The handlers in amazon_logs.py and amazon_metrics.py use these; none calls a cloud.
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import delete, select
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.monitor.common import Problem, Stream
from app.models import CloudMonitorItem

NAME = "amazon"
# The account in our ARNs: a placeholder, because the server is not a cloud account.
ACCOUNT = "000000000000"
Handler = Callable[["Ctx", dict[str, Any]], Awaitable[dict[str, Any] | Stream]]


@dataclass(frozen=True)
class Ctx:
    call: Call
    caller: Caller
    service: str
    region: str

    @property
    def session(self) -> AsyncSession:
        return self.call.session

    @property
    def now(self) -> datetime:
        return self.call.now

    def allow(self, name: str) -> None:
        """Refuses a name the key's monitor prefix does not cover."""
        if not self.caller.may_use_monitor(name):
            raise Problem("denied", "The key may not use this name.")

    def arn(self, kind: str, name: str) -> str:
        return f"arn:aws:{self.service_name}:{self.region}:{ACCOUNT}:{kind}{name}"

    @property
    def service_name(self) -> str:
        return "logs" if self.service == "logs" else "cloudwatch"


def epoch_ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def from_seconds(value: float) -> datetime:
    return datetime.fromtimestamp(value, UTC)


def from_ms(value: float) -> datetime:
    return datetime.fromtimestamp(value / 1000, UTC)


def key_of(arn_or_name: str, prefix: str = "") -> str:
    """The name a key refers to: the last part of an ARN, or the text as it is. An ARN that ends in
    ":*" names every item, so it is "*"."""
    if arn_or_name.endswith(":*"):
        return "*"
    tail = arn_or_name.rsplit(":", 1)[-1] if arn_or_name.startswith("arn:") else arn_or_name
    if prefix and tail.startswith(prefix):
        tail = tail[len(prefix) :]
    return tail


async def item_get(
    session: AsyncSession, scope: str, kind: str, name: str
) -> CloudMonitorItem | None:
    statement = select(CloudMonitorItem).where(
        CloudMonitorItem.cloud == NAME,
        CloudMonitorItem.scope == scope,
        CloudMonitorItem.kind == kind,
        CloudMonitorItem.name == name,
    )
    return (await session.execute(statement)).scalar_one_or_none()


async def item_put(
    session: AsyncSession, scope: str, kind: str, name: str, settings: dict[str, Any], now: datetime
) -> CloudMonitorItem:
    item = await item_get(session, scope, kind, name)
    if item is None:
        item = CloudMonitorItem(cloud=NAME, scope=scope, kind=kind, name=name, settings=settings)
        session.add(item)
    else:
        item.settings = settings
        item.updated_at = now
    await session.flush()
    return item


async def item_delete(session: AsyncSession, scope: str, kind: str, name: str) -> bool:
    item = await item_get(session, scope, kind, name)
    if item is None:
        return False
    await session.delete(item)
    await session.flush()
    return True


async def item_list(
    session: AsyncSession, scope: str, kind: str, prefix: str = "", limit: int = 1000
) -> list[CloudMonitorItem]:
    statement = (
        select(CloudMonitorItem)
        .where(
            CloudMonitorItem.cloud == NAME,
            CloudMonitorItem.scope == scope,
            CloudMonitorItem.kind == kind,
            CloudMonitorItem.name.startswith(prefix, autoescape=True),
        )
        .order_by(CloudMonitorItem.name)
        .limit(limit)
    )
    return list((await session.execute(statement)).scalars().all())


async def item_delete_prefix(session: AsyncSession, scope: str, kind: str, prefix: str) -> int:
    result = cast(
        CursorResult[Any],
        await session.execute(
            delete(CloudMonitorItem).where(
                CloudMonitorItem.cloud == NAME,
                CloudMonitorItem.scope == scope,
                CloudMonitorItem.kind == kind,
                CloudMonitorItem.name.startswith(prefix, autoescape=True),
            )
        ),
    )
    return result.rowcount or 0


def tags_of(settings: dict[str, Any]) -> dict[str, str]:
    tags = settings.get("tags") or {}
    return {str(key): str(value) for key, value in tags.items()} if isinstance(tags, dict) else {}


def tag_list(tags: dict[str, str]) -> list[dict[str, str]]:
    return [{"Key": key, "Value": value} for key, value in sorted(tags.items())]


def tags_from_map(raw: Any) -> dict[str, str]:
    """A tags map of Logs (`{"k": "v"}`), checked for its size."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > 50:
        raise Problem("invalid", "Tags are a map of at most 50 keys.")
    for key, value in raw.items():
        if not isinstance(value, str) or not 1 <= len(key) <= 128 or len(value) > 256:
            raise Problem("invalid", "A tag key is 1 to 128 characters and a value at most 256.")
    return {str(key): str(value) for key, value in raw.items()}


def tags_from_list(raw: Any) -> dict[str, str]:
    """A tags list of CloudWatch (`[{"Key": k, "Value": v}]`), checked for its size."""
    if raw is None:
        return {}
    if not isinstance(raw, list) or len(raw) > 50:
        raise Problem("invalid", "Tags are a list of at most 50 keys.")
    out: dict[str, str] = {}
    for item in raw:
        if not isinstance(item, dict) or not isinstance(item.get("Key"), str):
            raise Problem("invalid", "A tag needs a Key.")
        value = item.get("Value", "")
        if not isinstance(value, str) or not 1 <= len(item["Key"]) <= 128 or len(value) > 256:
            raise Problem("invalid", "A tag key is 1 to 128 characters and a value at most 256.")
        out[item["Key"]] = value
    return out
