"""Operations of the functions and build calls: get and list, and cancel for a build.

An operation's name ends with the ID of its build or deploy, and it is seen by the key that may see
that build or function. A name that is not ours is not found.
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call
from app.cloud.compute import google_functions_builds as builds
from app.cloud.compute import google_functions_json as j
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.tables_google_functions import CloudOperation
from app.cloud.topics import google_values as v

FILTER = "Operation filters are not built: every operation the key may see is listed."


async def _visible(session: AsyncSession, row: CloudOperation, prefix: str | None) -> bool:
    """A functions operation is seen through its function's name, a build operation through its
    build."""
    if row.api == "functions":
        target = str(row.metadata_json.get("target", ""))
        return x.may_see(prefix, target.rsplit("/", 1)[-1])
    build_id = row.name.rsplit("/", 1)[-1]
    build = await store.build_row(session, row.name.split("/")[1], row.name.split("/")[3], build_id)
    if build is None:
        return False
    return x.may_see(prefix, build.function_id, build.owner_prefix)


async def _found(
    call: Call, prefix: str | None, api: str, project: str, location: str, op_id: str
) -> CloudOperation:
    x.uuid_of(op_id, "The operation")
    name = x.operation_name(project, location, op_id)
    row = await store.operation_row(call.session, api, name)
    if row is None or not await _visible(call.session, row, prefix):
        raise v.missing(f"Operation not found: {name}.")
    return row


async def get(
    call: Call, prefix: str | None, api: str, project: str, location: str, op_id: str
) -> dict[str, Any]:
    if location != "global":
        x.check_location(call, project, location)
    return j.operation_json(await _found(call, prefix, api, project, location, op_id))


async def list_operations(
    call: Call, prefix: str | None, project: str, location: str, query: dict[str, str]
) -> dict[str, Any]:
    x.check_location(call, project, location)
    if query.get("filter"):
        raise v.later(FILTER)
    size, token = v.page_of(query)
    if prefix is None:
        return {"operations": []}
    rows = await store.operation_page(call.session, "functions", project, location, token, size + 1)
    shown = [row for row in rows[:size] if await _visible(call.session, row, prefix)]
    out: dict[str, Any] = {"operations": [j.operation_json(row) for row in shown]}
    if len(rows) > size:
        out["nextPageToken"] = rows[size - 1].name
    return out


async def cancel(
    call: Call, prefix: str | None, project: str, location: str, op_id: str
) -> dict[str, Any]:
    """Cancels a build's operation by cancelling its build. Only build operations can be
    cancelled."""
    await _found(call, prefix, "cloudbuild", project, location, op_id)
    await builds.cancel(call, prefix, project, location, op_id)
    return {}
