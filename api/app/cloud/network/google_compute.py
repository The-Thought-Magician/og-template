"""Compute Engine calls for load balancing (`/compute/v1/projects/...`): the shared pieces, and the
forwarding rules and target proxies. Every kind of resource is a `Kind`, and `family` makes its
list, insert, get, patch, update and delete calls, so each kind has one builder that checks its
document. A document that sets a field this machine cannot run is refused, never accepted.

A forwarding rule listens on 127.0.0.1 on the shared proxy; its `portRange` is kept, but all rules
share the proxy's one port (see docs/cloud/network-google.md)."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_filter, google_ops, google_refs
from app.cloud.network import google_path as paths
from app.cloud.network import google_pem as pem
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_path import Route
from app.cloud.network.settings_google import google_network_settings
from app.cloud.network.tables_google import NetworkGoogleResource

SERVICE = "compute"
LOOPBACK = "127.0.0.1"
# A key a builder returns under this name is sealed by the call, and never stored in the document.
SECRET = "_secret"
BASE = "https://www.googleapis.com/compute/v1/"
Build = Callable[[Call, Caller, str, str, dict[str, Any]], Awaitable[dict[str, Any]]]
Handler = Callable[[Call, Caller, Route], Awaitable[dict[str, Any]]]
REFUSED_BALANCER = (
    (
        "POST",
        "projects/*/global/backendServices/*/setSecurityPolicy",
        "Cloud Armor policies need Google's edge network.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/backendServices/*/setEdgeSecurityPolicy",
        "Cloud Armor policies need Google's edge network.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/backendServices/*/getHealth",
        "Health checks are not run here, so there is no health to report.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/backendServices/*/addSignedUrlKey",
        "Signed URLs need Google's edge network.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/backendServices/*/deleteSignedUrlKey",
        "Signed URLs need Google's edge network.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/urlMaps/*/invalidateCache",
        "There is no CDN cache here to invalidate.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/urlMaps/*/validate",
        "URL map tests are not run here; the map is checked when it is written.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/targetHttpsProxies/*/setSslPolicy",
        "SSL policies set the TLS versions Google's edge allows; they are not run here.",
    ),  # noqa: E501
    (
        "POST",
        "projects/*/global/targetHttpsProxies/*/setQuicOverride",
        "QUIC needs Google's edge network.",
    ),  # noqa: E501
    (
        "GET",
        "projects/*/aggregated/*",
        "Lists across all scopes are not run here; list each scope.",
    ),  # noqa: E501
    (
        "GET",
        "projects/*/regions/*/*",
        "Regional load balancing is not run here; only the global load balancer.",
    ),  # noqa: E501
)


@dataclass(frozen=True)
class Kind:
    collection: str
    name: str
    build: Build
    zonal: bool = False


def link(project: str, where: str, collection: str, name: str) -> str:
    place = f"zones/{where}" if where != "global" else "global"
    return f"{BASE}projects/{project}/{place}/{collection}/{name}"


def ref(url: str, project: str, collection: str) -> str:
    """The name of this project's global resource that a URL or a relative path names."""
    parts = url.rstrip("/").split("/")
    if len(parts) < 5 or parts[-2] != collection or parts[-3] != "global":
        raise values.invalid(f"The reference {url} must name a global {collection} resource.")
    if parts[-5] != "projects" or parts[-4] != project:
        raise values.invalid("The reference is to another project, which is not on this machine.")
    return parts[-1]


async def load(
    call: Call,
    project: str,
    where: str,
    collection: str,
    name: str,
    kind: str,
    *,
    lock: bool = False,
) -> NetworkGoogleResource:
    return await store.must(
        call.session, SERVICE, project, collection, name, kind, location=where, lock=lock
    )  # fmt: skip


async def exists(call: Call, project: str, collection: str, name: str, kind: str) -> None:
    """A referenced global resource must be there, and it is not locked."""
    await load(call, project, "global", collection, name, kind)


def body_of(call: Call) -> dict[str, Any]:
    limit = google_network_settings().google_network_max_document_bytes
    return values.json_body(call.request.body, limit)


async def save_op(
    call: Call, project: str, where: str, collection: str, kind: str, name: str, op_type: str
) -> dict[str, Any]:
    """Writes the operation of one change, done at once, and returns it."""
    op_name = google_ops.compute_name()
    # fmt: skip
    op = google_ops.compute_op(
        project,
        op_name,
        op_type,
        link(project, where, collection, name),
        name,
        call.now,
        zone=None if where == "global" else where,
    )
    await store.create(call.session, SERVICE, project, "operations", op_name, op, call.now,
                       kind="operation", location=where)  # fmt: skip
    return op


def family(kind: Kind) -> paths.Table:
    """The calls of one kind: list, insert, get, patch, update and delete."""
    # fmt: skip
    base = (
        f"projects/*/zones/*/{kind.collection}"
        if kind.zonal
        else f"projects/*/global/{kind.collection}"
    )
    one = f"{base}/*"

    def where_of(route: Route) -> str:
        return route.names[1] if kind.zonal else "global"

    def name_of(route: Route) -> str:
        return route.names[-1]

    async def listing(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        project, where = route.names[0], where_of(route)
        query = paths.params(call.request.query)
        keep = google_filter.parse(query.get("filter"))
        rows, more = await store.page(
            call.session, SERVICE, project, kind.collection, location=where,
            after=values.page_token_in(query.get("pageToken")),
            limit=values.page_size(query.get("maxResults")),
            keep=lambda row: values.allowed(caller.network_prefix, row.name)
            and (keep is None or keep(dict(row.body))),
        )  # fmt: skip
        out: dict[str, Any] = {"kind": f"compute#{kind.name}List", "id": "", "selfLink": "",
                               "items": [dict(row.body) for row in rows]}  # fmt: skip
        if more is not None:
            out["nextPageToken"] = values.page_token_out(more)
        return out

    async def get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        name = name_of(route)
        values.check_prefix(caller.network_prefix, name)
        row = await load(call, route.names[0], where_of(route), kind.collection, name, kind.name)
        return dict(row.body)

    async def insert(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        project, where = route.names[0], where_of(route)
        body = body_of(call)
        name = str(body.get("name", ""))
        values.check_name(name, kind.name)
        values.check_prefix(caller.network_prefix, name)
        doc = await kind.build(call, caller, project, where, body)
        secret = doc.pop(SECRET, None)
        doc["name"] = name
        doc.setdefault("creationTimestamp", values.stamp(call.now))
        doc["id"] = values.new_id()
        doc["selfLink"] = link(project, where, kind.collection, name)
        doc["kind"] = f"compute#{kind.name}"
        row = await store.create(
            call.session,
            SERVICE,
            project,
            kind.collection,
            name,
            doc,
            call.now,
            kind=kind.name,
            location=where,
        )
        if secret is not None:
            await pem.seal(call.session, call.settings, row, secret)
        return await save_op(call, project, where, kind.collection, kind.name, name, "insert")

    async def change(call: Call, caller: Caller, route: Route, merge: bool) -> dict[str, Any]:
        project, where, name = route.names[0], where_of(route), name_of(route)
        values.check_prefix(caller.network_prefix, name)
        body = body_of(call)
        row = await load(call, project, where, kind.collection, name, kind.name, lock=True)
        doc = {**dict(row.body), **body} if merge else {**body}
        doc.update(
            name=name,
            id=row.body.get("id", ""),
            selfLink=row.body.get("selfLink", ""),
            # fmt: skip
            kind=f"compute#{kind.name}",
            creationTimestamp=row.body.get("creationTimestamp", ""),
        )
        checked = await kind.build(call, caller, project, where, doc)
        checked.update(name=name, id=doc["id"], selfLink=doc["selfLink"], kind=doc["kind"],
                       creationTimestamp=doc["creationTimestamp"])  # fmt: skip
        await store.save(call.session, row, checked, call.now)
        # fmt: skip
        return await save_op(
            call, project, where, kind.collection, kind.name, name, "patch" if merge else "update"
        )

    async def patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        return await change(call, caller, route, merge=True)

    async def update(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        return await change(call, caller, route, merge=False)

    async def delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        project, where, name = route.names[0], where_of(route), name_of(route)
        values.check_prefix(caller.network_prefix, name)
        row = await load(call, project, where, kind.collection, name, kind.name, lock=True)
        await drop_if_unused(call, project, where, kind, name)
        await store.remove(call.session, row)
        return await save_op(call, project, where, kind.collection, kind.name, name, "delete")

    return [
        ("GET", base, listing),
        ("POST", base, insert),
        ("GET", one, get),
        ("PATCH", one, patch),
        ("PUT", one, update),
        ("DELETE", one, delete),
    ]


async def drop_if_unused(call: Call, project: str, where: str, kind: Kind, name: str) -> None:
    """Refuses to delete a resource that another one of this machine still points at."""
    del where
    await google_refs.check_unused(call.session, project, kind.collection, name, kind.name)


def refused_table() -> paths.Table:
    """Calls this machine refuses, each with the sentence that says why, so that the answer is
    the cloud's own refusal and not a missing address."""
    out: paths.Table = []
    for method, pattern, sentence in REFUSED_BALANCER:
        out.append((method, pattern, _refusing(sentence)))
    return out


def _refusing(sentence: str) -> Handler:
    async def refuse(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
        raise values.not_built(sentence)

    return refuse


# --- Operations -----------------------------------------------------------------------------


async def op_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project = route.names[0]
    query = paths.params(call.request.query)
    rows, more = await store.page(
        call.session, SERVICE, project, "operations", location="global",
        after=values.page_token_in(query.get("pageToken")),
        limit=values.page_size(query.get("maxResults")), keep=lambda row: True,
    )  # fmt: skip
    out: dict[str, Any] = {"kind": "compute#operationList", "id": "", "selfLink": "",
                           "items": [dict(row.body) for row in rows]}  # fmt: skip
    if more is not None:
        out["nextPageToken"] = values.page_token_out(more)
    return out


async def op_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    """A global or a zonal operation: a zonal one is stored under its zone, so the place is not
    checked here, only the name, which is unique in the project."""
    name = route.names[-1]
    row = await store.must(call.session, SERVICE, route.names[0], "operations", name, "operation")
    return dict(row.body)


async def op_wait(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await op_get(call, caller, route)


async def op_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    # fmt: skip
    row = await store.must(
        call.session, SERVICE, route.names[0], "operations", route.names[-1], "operation"
    )
    await store.remove(call.session, row)
    return {}


OPERATIONS: paths.Table = [
    ("GET", "projects/*/global/operations", op_list),
    ("GET", "projects/*/global/operations/*", op_get),
    ("POST", "projects/*/global/operations/*/wait", op_wait),
    ("DELETE", "projects/*/global/operations/*", op_delete),
    ("GET", "projects/*/zones/*/operations/*", op_get),
    ("DELETE", "projects/*/zones/*/operations/*", op_delete),
]
