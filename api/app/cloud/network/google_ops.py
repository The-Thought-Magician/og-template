"""Operations of the Google network calls. Every change here finishes when the call answers, so an
operation is written already DONE, and a client that waits on it gets the result at once. Each
service writes its operation in its own shape: Compute and Cloud DNS as their `Operation`, and API
Gateway and Certificate Manager as a long-running `Operation` with `done` and `response`.

The name of an operation of API Gateway or Certificate Manager starts with `net-`. Their list
address is shared with Secret Manager, so only the names this part made are read here."""

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.network import google_store as store
from app.cloud.network.google_values import missing, new_id, stamp
from app.cloud.network.tables_google import NetworkGoogleResource

NET_PREFIX = "net-"
COMPUTE_PREFIX = "operation-net-"  # the names of the compute operations this part makes
COLLECTION = "operations"
LINK = "https://www.googleapis.com/{service}/v1/projects/{project}/{where}/operations/{name}"


def compute_name() -> str:
    return f"{COMPUTE_PREFIX}{new_id()}"


def is_compute_net(name: str) -> bool:
    return name.startswith(COMPUTE_PREFIX)


def dns_name() -> str:
    return new_id()


def net_name() -> str:
    return f"{NET_PREFIX}{new_id()}"


def compute_op(
    project: str,
    name: str,
    op_type: str,
    target_link: str,
    target_id: str,
    now: datetime,
    *,
    zone: str | None = None,
) -> dict[str, Any]:
    """Compute's `Operation`, DONE at once."""
    where = f"zones/{zone}" if zone else "global"
    stamped = stamp(now)
    body: dict[str, Any] = {
        "kind": "compute#operation",
        "id": new_id(),
        "name": name,
        "operationType": op_type,
        "targetLink": target_link,
        "targetId": target_id,
        "status": "DONE",
        "statusMessage": "",
        "user": "",
        "progress": 100,
        "insertTime": stamped,
        "startTime": stamped,
        "endTime": stamped,
        "selfLink": LINK.format(service="compute", project=project, where=where, name=name),
    }
    if zone:
        body["zone"] = f"https://www.googleapis.com/compute/v1/projects/{project}/zones/{zone}"
    else:
        body["selfLinkWithId"] = body["selfLink"]
    return body


def dns_op(
    zone: str, op_type: str, zone_body: dict[str, Any] | None, now: datetime
) -> dict[str, Any]:
    """Cloud DNS's `Operation` of a zone, done at once."""
    return {
        "kind": "dns#operation",
        "id": dns_name(),
        "type": op_type,
        "status": "done",
        "startTime": stamp(now),
        "user": "",
        "zoneContext": {"newValue": zone_body or {}, "alsoKnownAs": zone},
    }


def net_op(
    project: str,
    location: str,
    name: str,
    verb: str,
    target: str,
    now: datetime,
    response: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The long-running `Operation` of API Gateway and Certificate Manager, done at once."""
    full = f"projects/{project}/locations/{location}/operations/{name}"
    stamped = stamp(now)
    metadata = {
        "createTime": stamped,
        "endTime": stamped,
        "target": target,
        "verb": verb,
        "statusMessage": "",
        "requestedCancellation": False,
        "apiVersion": "v1",
    }
    return {"name": full, "done": True, "metadata": metadata, "response": response or {}}


async def save(
    session: AsyncSession,
    service: str,
    project: str,
    location: str,
    name: str,
    body: dict[str, Any],
    now: datetime,
) -> None:
    await store.create(
        session, service, project, COLLECTION, name, body, now,
        kind="operation", location=location,
    )  # fmt: skip


def is_net(name: str) -> bool:
    return name.startswith(NET_PREFIX)


NET_SERVICES = ("apigateway", "certificatemanager")


async def find_net(
    session: AsyncSession, project: str, location: str, name: str
) -> NetworkGoogleResource:
    """The long-running operation of API Gateway or Certificate Manager with this name."""
    for service in NET_SERVICES:
        row = await store.find(session, service, project, COLLECTION, name, location=location)
        if row is not None:
            return row
    raise missing("operation", name)


async def list_net(
    session: AsyncSession, project: str, location: str, limit: int
) -> list[dict[str, Any]]:
    """The operations of both services of this location, in name order, up to `limit`. They are
    not paged: a client that needs more asks for them by name."""
    out: list[dict[str, Any]] = []
    for service in NET_SERVICES:
        rows, _ = await store.page(
            session, service, project, COLLECTION, location=location, after=None,
            limit=limit, keep=lambda row: is_net(row.name),
        )  # fmt: skip
        out.extend(dict(row.body) for row in rows)
    return sorted(out, key=lambda body: str(body.get("name", "")))[:limit]
