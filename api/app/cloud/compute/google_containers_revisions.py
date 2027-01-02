"""Revisions of services and worker pools: how one is named, started, stopped and deleted.

A revision is one container. When a service changes, its new revision starts first and the old one
stops after, so the old port is freed only once the new one runs. A stopped revision keeps its row,
so it can still be read, but it serves nothing and cannot take traffic.
"""

from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Refused
from app.cloud.compute import google_containers_store as store
from app.cloud.compute.google_containers_names import REVISION_ID, Scope
from app.cloud.compute.google_containers_runtime import Running, start, stop
from app.cloud.compute.google_containers_spec import Parsed
from app.cloud.compute.tables_google_containers import CloudRunResource, CloudRunRevision
from app.cloud.containers import ContainerDriver
from app.cloud.topics import google_values as v

# A revision name is at most 63 characters, as Cloud Run takes it.
NAME_MAX = 63
NO_REVISION = "That revision was not found on this machine."


def revision_id_of(rid: str, number: int, uid: str, requested: Any) -> str:
    """The ID of a new revision: the one the client asked for, which must start with the name and a
    dash, or a made one."""
    if requested not in (None, ""):
        name = v.text_of(requested, "The revision name")
        if REVISION_ID.fullmatch(name) is None or not name.startswith(rid + "-"):
            raise v.bad(
                "A revision name starts with the service's name and a dash, with lower-case "
                "letters, digits and dashes."
            )
        return name
    base = rid[:40].rstrip("-")
    made = f"{base}-{number:05d}-{uid[:3]}"
    return made[:NAME_MAX].rstrip("-")


def requested_of(template: Any) -> Any:
    """The revision name a template asks for. A template that is not an object is refused by the
    parser."""
    return template.get("revision") if isinstance(template, dict) else None


async def serving_port(session: AsyncSession, row: CloudRunResource) -> int | None:
    """The port of the revision that takes the traffic, or None when it does not run."""
    if not row.latest_revision:
        return None
    found = await store.revision(
        session, row.kind, row.project, row.location, row.resource_id, row.latest_revision
    )
    return found.host_port if found is not None and found.running else None


async def start_revision(
    session: AsyncSession,
    driver: ContainerDriver,
    scope: Scope,
    *,
    kind: str,
    rid: str,
    number: int,
    uid: str,
    parsed: Parsed,
    when: datetime,
) -> tuple[CloudRunRevision, Running]:
    """Starts the container of a revision. Returns its row, marked as running, for the caller to
    add."""
    running = await start(
        driver,
        scope.settings,
        scope.containers,
        kind=kind,
        project=scope.project,
        location=scope.location,
        resource_id=rid,
        number=number,
        container=parsed.container,
        volumes=parsed.volumes,
        used_ports=await store.used_ports(session),
    )
    row = store.new_revision(
        kind=kind,
        project=scope.project,
        location=scope.location,
        resource_id=rid,
        revision_id=parsed.revision_name,
        uid=uid,
        number=number,
        body=parsed.template,
        extra={},
        when=when,
    )
    mark_running(row, running)
    return row, running


def mark_running(row: CloudRunRevision, running: Running) -> None:
    row.running = True
    row.container = running.container_id
    row.host_port = running.port
    row.extra = {"volumes": list(running.volumes)}


async def stop_revision(driver: ContainerDriver, row: CloudRunRevision) -> None:
    """Stops a running revision and frees its port and folders. The row stays, marked as not
    running."""
    if not row.running:
        return
    await stop(driver, row.container, list(row.extra.get("volumes", [])))
    row.running = False
    row.container = ""
    row.host_port = None
    row.extra = {"volumes": []}


def check_can_delete(parent: CloudRunResource, revision_id: str) -> None:
    """The revision that takes the traffic cannot be deleted; a newer one must take it first."""
    if parent.latest_revision == revision_id:
        raise Refused(
            "FAILED_PRECONDITION",
            "This revision takes the traffic: change the service to a new revision before deleting "
            "it.",
            400,
        )


def not_found() -> Refused:
    return v.missing(NO_REVISION)
