"""Services, worker pools and jobs of the Cloud Run calls: create, read, list, update and delete.

A change that alters the template starts a new revision. The new container starts first, then the
old one stops, so a failed start leaves the old revision serving. Every write answers with a
finished operation, which the client can read again under its name.
"""

from contextlib import suppress
from typing import Any

from app.cloud.call import Refused
from app.cloud.compute import google_containers_store as store
from app.cloud.compute.google_containers_names import (
    TYPE_URL,
    Scope,
    check_id,
    check_visible,
    full_name,
    new_operation_id,
    revision_name,
)
from app.cloud.compute.google_containers_revisions import (
    check_can_delete,
    not_found,
    requested_of,
    revision_id_of,
    serving_port,
    start_revision,
    stop_revision,
)
from app.cloud.compute.google_containers_runtime import check_enabled, open_driver
from app.cloud.compute.google_containers_spec import (
    BY_REVISION,
    JOB_ACCEPT,
    OUTPUT_ONLY,
    POOL_ACCEPT,
    SERVICE_ACCEPT,
    Parsed,
    parse_job,
    parse_service,
    parse_worker_pool,
)
from app.cloud.compute.google_containers_values import (
    etag_of,
    new_uid,
    operation_body,
    page,
    resource_out,
    revision_out,
)
from app.cloud.compute.tables_google_containers import CloudRunResource, CloudRunRevision
from app.cloud.containers import ContainerDriver
from app.cloud.topics import google_values as v

ID_PARAM = {"service": "serviceId", "worker_pool": "workerPoolId", "job": "jobId"}
COLLECTION = {"service": "services", "worker_pool": "workerPools", "job": "jobs"}
TYPE = {"service": "Service", "worker_pool": "WorkerPool", "job": "Job"}
ACCEPT = {"service": SERVICE_ACCEPT, "worker_pool": POOL_ACCEPT, "job": JOB_ACCEPT}
LIMIT = (
    "This machine already keeps as many services, worker pools and jobs as it allows: delete one "
    "first."
)
REVISION_LIMIT = "This resource keeps as many revisions as it allows: delete an old revision first."
ETAG = "The resource changed since it was read: read it again and send its new etag."
NOT_FOUND = "That was not found on this machine."
TRAFFIC = "Only the latest revision runs here: send the traffic to it, or to no revision."


def _parse(scope: Scope, kind: str, body: dict[str, Any], revision_id: str) -> Parsed:
    if kind == "service":
        return parse_service(body, revision_id, scope.settings)
    if kind == "worker_pool":
        return parse_worker_pool(body, revision_id, scope.settings)
    return parse_job(body, scope.settings)


def _finish(
    scope: Scope,
    kind: str,
    target: str,
    verb: str,
    response: dict[str, Any],
    type_name: str | None = None,
) -> dict[str, Any]:
    """Records a finished operation for the caller's key, and returns it as the answer. Its response
    is a protobuf Any, so it names its type in @type, which is the resource's own type unless one
    is given."""
    op_id = new_operation_id()
    typed = {"@type": TYPE_URL + (type_name or TYPE[kind]), **response}
    body = operation_body(
        scope.project, scope.location, op_id, TYPE[kind], verb, target, scope.call.now, typed
    )
    scope.call.session.add(
        store.new_operation(
            project=scope.project,
            location=scope.location,
            op_id=op_id,
            target=body["metadata"]["target"],
            owner=scope.caller.run_prefix or "",
            body=body,
            when=scope.call.now,
        )
    )
    return body


async def _row(scope: Scope, kind: str, rid: str) -> CloudRunResource:
    check_visible(scope.caller.run_prefix, rid, writing=False)
    row = await store.resource(scope.call.session, kind, scope.project, scope.location, rid)
    if row is None:
        raise v.missing(NOT_FOUND)
    return row


async def create(
    scope: Scope, kind: str, query: dict[str, str], body: dict[str, Any]
) -> dict[str, Any]:
    """Makes a service, worker pool or job. A service or pool starts its first revision before it is
    saved."""
    session, now = scope.call.session, scope.call.now
    rid = check_id(kind, query.get(ID_PARAM[kind], ""), "The ID")
    check_visible(scope.caller.run_prefix, rid, writing=True)
    if await store.resource(session, kind, scope.project, scope.location, rid) is not None:
        raise v.exists(f"{full_name(scope.project, scope.location, kind, rid)} already exists.")
    if await store.resource_count(session) >= scope.settings.google_containers_max_resources:
        raise Refused("RESOURCE_EXHAUSTED", LIMIT, 429)
    uid, revision_uid = new_uid(), new_uid()
    requested = requested_of(body.get("template"))
    revision_id = "" if kind == "job" else revision_id_of(rid, 1, revision_uid, requested)
    parsed = _parse(scope, kind, body, revision_id)
    if kind == "job":
        row = store.new_resource(
            kind=kind,
            project=scope.project,
            location=scope.location,
            resource_id=rid,
            uid=uid,
            body=parsed.body,
            etag=etag_of(parsed.body),
            owner=scope.caller.run_prefix or "",
            latest="",
            when=now,
        )
        session.add(row)
        await session.flush()
        return _finish(
            scope,
            kind,
            full_name(scope.project, scope.location, kind, rid),
            "create",
            resource_out(row, None),
        )
    check_enabled(scope.settings, scope.containers)
    async with open_driver(scope.containers) as driver:
        rev, running = await start_revision(
            session,
            driver,
            scope,
            kind=kind,
            rid=rid,
            number=1,
            uid=revision_uid,
            parsed=parsed,
            when=now,
        )
        row = store.new_resource(
            kind=kind,
            project=scope.project,
            location=scope.location,
            resource_id=rid,
            uid=uid,
            body=parsed.body,
            etag=etag_of(parsed.body),
            owner=scope.caller.run_prefix or "",
            latest=revision_id,
            when=now,
        )
        try:
            session.add(row)
            session.add(rev)
            await session.flush()
        except BaseException:
            await _undo_start(driver, rev)
            raise
    return _finish(
        scope,
        kind,
        full_name(scope.project, scope.location, kind, rid),
        "create",
        resource_out(row, running.port),
    )


async def _undo_start(driver: ContainerDriver, rev: CloudRunRevision) -> None:
    """Stops a revision whose rows could not be saved, so its container is not left running."""
    with suppress(Refused):
        await stop_revision(driver, rev)


async def get(scope: Scope, kind: str, rid: str) -> dict[str, Any]:
    row = await _row(scope, kind, rid)
    return resource_out(row, await serving_port(scope.call.session, row))


async def list_(scope: Scope, kind: str, query: dict[str, str]) -> dict[str, Any]:
    """The resources this key may see, one page at a time, in name order."""
    size, token = v.page_of(query)
    prefix = scope.caller.run_prefix
    if prefix is None:
        return page(COLLECTION[kind], [], "")
    session = scope.call.session
    rows = await store.resources(session, kind, scope.project, scope.location, token, prefix, size)
    following = ""
    if len(rows) > size:
        following = rows[size - 1].resource_id
        rows = rows[:size]
    items = [resource_out(r, await serving_port(session, r)) for r in rows]
    return page(COLLECTION[kind], items, following)


def _changed(
    kind: str, query: dict[str, str], body: dict[str, Any]
) -> tuple[set[str] | None, dict[str, Any]]:
    """The top-level fields a change sets, or None for a full replace. Names outside the kind are
    refused."""
    mask = query.get("updateMask", "")
    if mask == "":
        return None, {k: val for k, val in body.items() if k not in OUTPUT_ONLY}
    tops = {field.split(".")[0] for field in v.mask_of(mask)}
    outside = sorted(tops - ACCEPT[kind])
    if outside:
        raise v.bad(f"updateMask names a field that cannot change here: {outside[0]}.")
    return tops, body


async def patch(
    scope: Scope, kind: str, rid: str, query: dict[str, str], body: dict[str, Any]
) -> dict[str, Any]:
    """Changes a resource. A changed template starts a new revision first; the old one stops after
    it runs."""
    session, now = scope.call.session, scope.call.now
    check_visible(scope.caller.run_prefix, rid, writing=True)
    row = await store.resource(session, kind, scope.project, scope.location, rid)
    if row is None:
        if query.get("allowMissing") == "true":
            return await create(scope, kind, {ID_PARAM[kind]: rid}, body)
        raise v.missing(NOT_FOUND)
    if body.get("etag") not in (None, "", row.etag):
        raise Refused("ABORTED", ETAG, 409)
    tops, fields = _changed(kind, query, body)
    merged = dict(fields) if tops is None else dict(row.body)
    if tops is not None:
        for key in tops:
            if key in body:
                merged[key] = body[key]
            else:
                merged.pop(key, None)
    revisions = (
        []
        if kind == "job"
        else await store.revisions(session, kind, scope.project, scope.location, rid)
    )
    number = max((r.number for r in revisions), default=0) + 1
    revision_uid = new_uid()
    requested = requested_of(merged.get("template"))
    revision_id = "" if kind == "job" else revision_id_of(rid, number, revision_uid, requested)
    parsed = _parse(scope, kind, merged, revision_id)
    changed = kind != "job" and (
        query.get("forceNewRevision") == "true" or parsed.template != row.body.get("template")
    )
    if kind == "service":
        target = revision_id if changed else row.latest_revision
        for item in parsed.traffic:
            if item["type"] == BY_REVISION and item["revision"] != target:
                raise Refused("FAILED_PRECONDITION", TRAFFIC, 400)
    if changed:
        check_enabled(scope.settings, scope.containers)
        if any(r.revision_id == revision_id for r in revisions):
            raise v.exists(f"A revision named {revision_id} already exists.")
        if len(revisions) >= scope.settings.google_containers_max_revisions:
            raise Refused("RESOURCE_EXHAUSTED", REVISION_LIMIT, 429)
        async with open_driver(scope.containers) as driver:
            rev, _ = await start_revision(
                session,
                driver,
                scope,
                kind=kind,
                rid=rid,
                number=number,
                uid=revision_uid,
                parsed=parsed,
                when=now,
            )
            try:
                session.add(rev)
                await session.flush()
                for old in revisions:
                    await stop_revision(driver, old)
                await session.flush()
            except BaseException:
                await _undo_start(driver, rev)
                raise
        row.latest_revision = revision_id
    row.body = parsed.body
    row.generation += 1
    row.update_time = now
    row.etag = etag_of(parsed.body)
    await session.flush()
    target = full_name(scope.project, scope.location, kind, rid)
    return _finish(
        scope, kind, target, "update", resource_out(row, await serving_port(session, row))
    )


async def delete(scope: Scope, kind: str, rid: str, query: dict[str, str]) -> dict[str, Any]:
    """Stops every container of a resource, then deletes its rows. Nothing is kept for a later
    undelete."""
    session = scope.call.session
    check_visible(scope.caller.run_prefix, rid, writing=True)
    row = await store.resource(session, kind, scope.project, scope.location, rid)
    if row is None:
        raise v.missing(NOT_FOUND)
    if query.get("etag", "") not in ("", row.etag):
        raise Refused("ABORTED", ETAG, 409)
    response = resource_out(row, await serving_port(session, row))
    revisions = (
        []
        if kind == "job"
        else await store.revisions(session, kind, scope.project, scope.location, rid)
    )
    if any(r.running for r in revisions):
        async with open_driver(scope.containers) as driver:
            for rev in revisions:
                await stop_revision(driver, rev)
    for rev in revisions:
        await session.delete(rev)
    await session.delete(row)
    await session.flush()
    return _finish(
        scope, kind, full_name(scope.project, scope.location, kind, rid), "delete", response
    )


async def revision_get(scope: Scope, kind: str, rid: str, revision_id: str) -> dict[str, Any]:
    await _row(scope, kind, rid)
    found = await store.revision(
        scope.call.session, kind, scope.project, scope.location, rid, revision_id
    )
    if found is None:
        raise not_found()
    return revision_out(found)


async def revision_list(scope: Scope, kind: str, rid: str, query: dict[str, str]) -> dict[str, Any]:
    """Every revision of the resource, newest last. A resource keeps few, so one list has them
    all."""
    v.page_of(query)
    await _row(scope, kind, rid)
    found = await store.revisions(scope.call.session, kind, scope.project, scope.location, rid)
    return page("revisions", [revision_out(r) for r in found], "")


async def revision_delete(
    scope: Scope, kind: str, rid: str, revision_id: str, query: dict[str, str]
) -> dict[str, Any]:
    session = scope.call.session
    check_visible(scope.caller.run_prefix, rid, writing=True)
    parent = await store.resource(session, kind, scope.project, scope.location, rid)
    if parent is None:
        raise v.missing(NOT_FOUND)
    found = await store.revision(session, kind, scope.project, scope.location, rid, revision_id)
    if found is None:
        raise not_found()
    check_can_delete(parent, revision_id)
    response = revision_out(found)
    if found.running:
        async with open_driver(scope.containers) as driver:
            await stop_revision(driver, found)
    await session.delete(found)
    await session.flush()
    name = revision_name(scope.project, scope.location, kind, rid, revision_id)
    return _finish(scope, kind, name, "delete", response, type_name="Revision")
