"""The small pieces that the Certificate Manager parts share: the names of the collections, the JSON
body, full names, labels, the id in the query, the long-running operation of a change, and the
paged listing. They were in google_certs.py; the parts that need them import them from here, so
no part imports another one back."""

from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import google_ops
from app.cloud.network import google_path as paths
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_path import Route
from app.cloud.network.settings_google import google_network_settings

SERVICE = "certificatemanager"
CERTS = "certificates"
MAPS = "certificateMaps"
ENTRIES = "certificateMapEntries"
DNS_AUTHS = "dnsAuthorizations"
ISSUERS = "certificateIssuanceConfigs"
TRUSTS = "trustConfigs"


def json_of(call: Call) -> dict[str, Any]:
    return values.json_body(
        call.request.body, google_network_settings().google_network_max_document_bytes
    )  # noqa: E501


def full_name(project: str, location: str, *parts: str) -> str:
    return "/".join([f"projects/{project}", f"locations/{location}", *parts])


def labels_of(body: dict[str, Any]) -> dict[str, str]:
    labels = body.get("labels", {})
    if not isinstance(labels, dict) or len(labels) > 64:
        raise values.invalid("labels must be an object of at most 64 entries.")
    return {str(key): str(value) for key, value in labels.items()}


def id_of(call: Call, key: str, kind: str) -> str:
    value = paths.params(call.request.query).get(key, "")
    values.check_name(value, kind)
    return value


async def op_of(
    call: Call, project: str, location: str, verb: str, target: str, response: dict[str, Any]
) -> dict[str, Any]:  # noqa: E501
    name = google_ops.net_name()
    op = google_ops.net_op(project, location, name, verb, target, call.now, response)
    await google_ops.save(call.session, SERVICE, project, location, name, op, call.now)
    return op


async def listing_of(
    call: Call, caller: Caller, route: Route, collection: str, key: str, parent: str | None
) -> dict[str, Any]:  # noqa: E501
    project, location = route.names[0], route.names[1]  # the map's name is the parent
    query = paths.params(call.request.query)
    rows, more = await store.page(
        call.session,
        SERVICE,
        project,
        collection,
        location=location,
        parent=parent,
        after=values.page_token_in(query.get("pageToken")),
        limit=values.page_size(query.get("pageSize")),
        keep=lambda row: values.allowed(caller.network_prefix, row.name),
    )  # noqa: E501
    out: dict[str, Any] = {key: [dict(row.body) for row in rows]}
    if more is not None:
        out["nextPageToken"] = values.page_token_out(more)
    return out
