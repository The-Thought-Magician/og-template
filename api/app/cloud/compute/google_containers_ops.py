"""Operations of the Cloud Run calls. Every write finishes when it answers, so an operation is
always done.

A key reads, lists and deletes only the operations it made. The list is the key's own, so a key with
no prefix sees none.
"""

from typing import Any

from app.cloud.call import Refused
from app.cloud.compute import google_containers_store as store
from app.cloud.compute.google_containers_names import Scope
from app.cloud.compute.google_containers_values import operation_out, page
from app.cloud.compute.tables_google_containers import CloudRunOperation
from app.cloud.topics import google_values as v

NOT_FOUND = "That operation was not found on this machine."
NOTHING_TO_CANCEL = "Operations here finish when the call answers, so there is nothing to cancel."


def _owned(scope: Scope, row: CloudRunOperation | None) -> CloudRunOperation:
    prefix = scope.caller.run_prefix
    if row is None or prefix is None or row.owner_prefix != prefix:
        raise v.missing(NOT_FOUND)
    return row


async def get(scope: Scope, op_id: str) -> dict[str, Any]:
    row = _owned(
        scope, await store.operation(scope.call.session, scope.project, scope.location, op_id)
    )
    return operation_out(row)


async def list_(scope: Scope, query: dict[str, str]) -> dict[str, Any]:
    size, token = v.page_of(query)
    prefix = scope.caller.run_prefix
    if prefix is None:
        return page("operations", [], "")
    rows = await store.operations(
        scope.call.session, scope.project, scope.location, prefix, token, size
    )
    following = ""
    if len(rows) > size:
        following = rows[size - 1].op_id
        rows = rows[:size]
    return page("operations", [operation_out(r) for r in rows], following)


async def delete(scope: Scope, op_id: str) -> dict[str, Any]:
    session = scope.call.session
    row = _owned(scope, await store.operation(session, scope.project, scope.location, op_id))
    await session.delete(row)
    await session.flush()
    return {}


async def cancel(scope: Scope, op_id: str) -> dict[str, Any]:
    _owned(scope, await store.operation(scope.call.session, scope.project, scope.location, op_id))
    raise Refused("FAILED_PRECONDITION", NOTHING_TO_CANCEL, 400)
