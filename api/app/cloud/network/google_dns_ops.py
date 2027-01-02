"""Operations of Cloud DNS (`/dns/v1/projects/.../operations`, and the zone's own list). Every
change
writes its operation, done at once. Cancelling is refused, as nothing is left to cancel."""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_path as paths
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_path import Route
from app.cloud.network.tables_google import NetworkGoogleResource

SERVICE = "dns"


async def zone_op_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name = route.names
    values.check_prefix(caller.network_prefix, name)
    await store.must(call.session, SERVICE, project, "managedZones", name, "managed zone")
    rows, _ = await store.page(
        call.session,
        SERVICE,
        project,
        "operations",
        parent=name,
        # fmt: skip
        after=None,
        limit=values.MAX_PAGE,
        keep=lambda row: True,
    )
    # fmt: skip
    return {
        "kind": "dns#managedZoneOperationsListResponse",
        "operations": [dict(r.body) for r in rows],
    }


async def _op_row(session: AsyncSession, project: str, name: str) -> NetworkGoogleResource:
    query = select(NetworkGoogleResource).where(
        NetworkGoogleResource.service == SERVICE, NetworkGoogleResource.project == project,
        NetworkGoogleResource.collection == "operations", NetworkGoogleResource.name == name,
    )  # fmt: skip
    row = (await session.execute(query)).scalar_one_or_none()
    if row is None:
        raise values.missing("operation", name)
    return row


async def op_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, name = route.names[0], route.names[-1]
    return dict((await _op_row(call.session, project, name)).body)


async def op_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project = route.names[0]
    query = paths.params(call.request.query)
    # fmt: skip
    rows, more = await store.page(
        call.session,
        SERVICE,
        project,
        "operations",
        after=values.page_token_in(query.get("pageToken")),
        # fmt: skip
        limit=values.page_size(query.get("maxResults")),
        keep=lambda row: True,
    )
    out: dict[str, Any] = {"operations": [dict(r.body) for r in rows]}
    if more is not None:
        out["nextPageToken"] = values.page_token_out(more)
    return out


async def op_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    await call.session.delete(await _op_row(call.session, route.names[0], route.names[-1]))
    return {}


async def op_cancel(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    await _op_row(call.session, route.names[0], route.names[-1])
    raise values.precondition("The operation is already done, so it cannot be cancelled.")
