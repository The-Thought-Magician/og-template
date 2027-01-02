"""Certificate Manager calls (`/v1/projects/*/locations/*/certificates|certificateMaps`):
certificates,
the maps that choose a certificate by host name, and their entries. A certificate is self-managed
(a PEM pair, checked before it is kept) or managed (issued by our own authority for its domains, at
once). Its key is sealed with CLOUD_SECRET and never shown. A map is used by an HTTPS target proxy
of the load balancer, which picks the certificate for each host name.

DNS authorizations and issuance configs are in google_certs_dns, and trust configs in
google_certs_trust; their routes are added at the end of this file."""

from typing import Any

from sqlalchemy import select

from app.cloud.auth import Caller
from app.cloud.call import Call
from app.cloud.network import authority, google_certs_dns, google_certs_trust, google_refs
from app.cloud.network import google_pem as pem
from app.cloud.network import google_store as store
from app.cloud.network import google_values as values
from app.cloud.network.google_certs_common import CERTS, ENTRIES, MAPS, SERVICE
from app.cloud.network.google_certs_common import full_name as _full
from app.cloud.network.google_certs_common import id_of as _id
from app.cloud.network.google_certs_common import json_of as _json
from app.cloud.network.google_certs_common import labels_of as _labels
from app.cloud.network.google_certs_common import listing_of as _listing
from app.cloud.network.google_certs_common import op_of as _op
from app.cloud.network.google_path import Route, Table
from app.cloud.network.google_ssl import domains_of
from app.cloud.network.settings_google import google_network_settings
from app.cloud.network.tables_google import NetworkGoogleResource

MAX_ENTRY_CERTS = 10
SCOPES = ("DEFAULT", "ALL_REGIONS")
REFUSED_MAP = {"gclbTargets": "Attaching a map to a load balancer is done on its HTTPS proxy here."}


async def _exists_cert(call: Call, project: str, location: str, full: str) -> str:
    parts = full.split("/")
    if len(parts) != 6 or parts[1] != project or parts[3] != location or parts[4] != CERTS:
        raise values.invalid(f"The certificate {full} must be in this project and location.")
    await store.must(
        call.session, SERVICE, project, CERTS, parts[5], "certificate", location=location
    )  # noqa: E501
    return parts[5]


def _certificate_body(
    call: Call, name: str, location: str, project: str, body: dict[str, Any]
) -> dict[str, Any]:  # noqa: E501
    del call
    values.refused_field(body)
    scope = body.get("scope", "DEFAULT")
    if scope not in SCOPES:
        raise values.not_built("Only the DEFAULT and ALL_REGIONS scopes are run here.")
    return {
        "name": _full(project, location, CERTS, name),
        "description": str(body.get("description", "")),
        "labels": _labels(body),
        "scope": scope,
        "createTime": "",
        "updateTime": "",
        "usedBy": [],
    }


async def _issue_or_check(
    call: Call, body: dict[str, Any], project: str, location: str
) -> tuple[dict[str, Any], str | None]:  # noqa: E501
    """The certificate part of a document, and the key to seal: self-managed is checked, and a
    managed one is issued by the authority for its domains, after its references are checked."""
    self_managed = body.get("selfManaged")
    managed = body.get("managed")
    if bool(self_managed) == bool(managed):
        raise values.invalid("A certificate needs exactly one of selfManaged or managed.")
    if self_managed:
        certificate = str((self_managed or {}).get("pemCertificate", ""))
        key = str((self_managed or {}).get("pemPrivateKey", ""))
        if not certificate or not key:
            raise values.invalid(
                "A self-managed certificate needs pemCertificate and pemPrivateKey."
            )  # noqa: E501
        parsed, not_after = pem.check_pair(certificate, key)
        return (
            {
                "selfManaged": {"pemCertificate": pem.pem_of(parsed)},
                "pemCertificate": pem.pem_of(parsed),
                "expireTime": values.stamp(not_after.replace(tzinfo=None)),
                "sanDnsnames": [],
            },
            key,
        )  # noqa: E501
    managed = managed or {}
    domains = domains_of(managed)
    default_days = google_network_settings().google_network_certificate_days
    plan = await google_certs_dns.plan(
        call.session, project, location, managed, domains, default_days
    )
    certificate_pem, chain_pem = await authority.issue(call.session, domains, plan.days)
    kept: dict[str, Any] = {
        "state": "ACTIVE",
        "domains": domains,
        "provisioningIssue": {},
        "authorizationAttemptInfo": [],
    }  # noqa: E501
    if plan.authorizations:
        kept["dnsAuthorizations"] = plan.authorizations
    if plan.issuance:
        kept["issuanceConfig"] = plan.issuance
    # The authority keeps its keys, so a managed certificate has no key here to seal.
    return (
        {
            "managed": kept,
            "pemCertificate": certificate_pem + chain_pem,
            "expireTime": values.stamp(pem.leaf_expiry(certificate_pem)),
            "sanDnsnames": domains,
        },
        None,
    )


# --- Certificates ---------------------------------------------------------------------------


async def cert_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _listing(call, caller, route, CERTS, "certificates", None)


async def cert_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location = route.names
    name = _id(call, "certificateId", "certificate")
    values.check_prefix(caller.network_prefix, name)
    body = _json(call)
    doc = _certificate_body(call, name, location, project, body)
    part, key = await _issue_or_check(call, body, project, location)
    doc.update(part)
    doc["createTime"] = doc["updateTime"] = values.stamp(call.now)
    row = await store.create(
        call.session,
        SERVICE,
        project,
        CERTS,
        name,
        doc,
        call.now,
        kind="certificate",
        location=location,
    )  # noqa: E501
    if key is not None:
        await pem.seal(call.session, call.settings, row, key)
    return await _op(call, project, location, "create", doc["name"], doc)


async def cert_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session, SERVICE, project, CERTS, name, "certificate", location=location
    )  # noqa: E501
    return dict(row.body)


async def cert_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    body = _json(call)
    if any(key in body for key in ("selfManaged", "managed", "scope")):
        raise values.precondition("A certificate's content cannot change; make a new certificate.")
    row = await store.must(
        call.session, SERVICE, project, CERTS, name, "certificate", location=location, lock=True
    )  # noqa: E501
    new = dict(row.body)
    if "description" in body:
        new["description"] = str(body["description"])
    if "labels" in body:
        new["labels"] = _labels(body)
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await _op(call, project, location, "update", new["name"], new)


async def cert_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session, SERVICE, project, CERTS, name, "certificate", location=location, lock=True
    )  # noqa: E501
    full = row.body["name"]
    for entry in await store.everything(call.session, SERVICE, ENTRIES):
        if full in entry.body.get("certificates", []):
            raise values.precondition("A map entry uses this certificate; remove the entry first.")
    await store.remove(call.session, row)
    return await _op(call, project, location, "delete", full, {})


# --- Maps -----------------------------------------------------------------------------------


async def map_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    return await _listing(call, caller, route, MAPS, "certificateMaps", None)


async def map_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location = route.names
    name = _id(call, "certificateMapId", "certificate map")
    values.check_prefix(caller.network_prefix, name)
    body = _json(call)
    for key, sentence in REFUSED_MAP.items():
        if body.get(key):
            raise values.not_built(sentence)
    doc = {
        "name": _full(project, location, MAPS, name),
        "description": str(body.get("description", "")),
        "labels": _labels(body),
        "createTime": values.stamp(call.now),
        "updateTime": values.stamp(call.now),
    }  # noqa: E501
    await store.create(
        call.session,
        SERVICE,
        project,
        MAPS,
        name,
        doc,
        call.now,
        kind="certificate map",
        location=location,
    )  # noqa: E501
    return await _op(call, project, location, "create", doc["name"], doc)


async def map_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session, SERVICE, project, MAPS, name, "certificate map", location=location
    )  # noqa: E501
    return dict(row.body)


async def map_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    body = _json(call)
    for key, sentence in REFUSED_MAP.items():
        if body.get(key):
            raise values.not_built(sentence)
    row = await store.must(
        call.session, SERVICE, project, MAPS, name, "certificate map", location=location, lock=True
    )  # noqa: E501
    new = dict(row.body)
    if "description" in body:
        new["description"] = str(body["description"])
    if "labels" in body:
        new["labels"] = _labels(body)
    new["updateTime"] = values.stamp(call.now)
    await store.save(call.session, row, new, call.now)
    return await _op(call, project, location, "update", new["name"], new)


async def map_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, name = route.names
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session, SERVICE, project, MAPS, name, "certificate map", location=location, lock=True
    )  # noqa: E501
    if await _has_entries(call, project, location, name):
        raise values.precondition("The map still has entries; delete them first.")
    await google_refs.check_unused(call.session, project, MAPS, name, "certificate map")
    await store.remove(call.session, row)
    return await _op(call, project, location, "delete", row.body["name"], {})


async def _has_entries(call: Call, project: str, location: str, name: str) -> bool:
    query = (
        select(NetworkGoogleResource.id)
        .where(
            NetworkGoogleResource.service == SERVICE,
            NetworkGoogleResource.project == project,
            NetworkGoogleResource.location == location,
            NetworkGoogleResource.collection == ENTRIES,
            NetworkGoogleResource.parent == name,
        )
        .limit(1)
    )  # noqa: E501
    return (await call.session.execute(query)).first() is not None


# --- Map entries ----------------------------------------------------------------------------


def _host(body: dict[str, Any]) -> tuple[str, str]:
    """The host name of an entry, or PRIMARY for the certificate of every host not matched."""
    hostname, matcher = body.get("hostname"), body.get("matcher")
    if bool(hostname) == bool(matcher):
        raise values.invalid("An entry needs exactly one of hostname or matcher.")
    if matcher:
        if matcher != "PRIMARY":
            raise values.not_built("Only the PRIMARY matcher is run here.")
        return "", "PRIMARY"
    host = domains_of({"domains": [hostname]})[0]
    return host, ""


async def entry_list(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    map_name = route.names[2]
    values.check_prefix(caller.network_prefix, map_name)
    return await _listing(call, caller, route, ENTRIES, "certificateMapEntries", map_name)


async def entry_create(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, map_name = route.names
    values.check_prefix(caller.network_prefix, map_name)
    name = _id(call, "certificateMapEntryId", "certificate map entry")
    values.check_prefix(caller.network_prefix, name)
    await store.must(
        call.session, SERVICE, project, MAPS, map_name, "certificate map", location=location
    )  # noqa: E501
    body = _json(call)
    doc = await _entry_doc(call, project, location, map_name, name, body)
    await store.create(
        call.session,
        SERVICE,
        project,
        ENTRIES,
        name,
        doc,
        call.now,
        kind="certificate map entry",
        location=location,
        parent=map_name,
    )  # noqa: E501
    return await _op(call, project, location, "create", doc["name"], doc)


async def _entry_doc(
    call: Call, project: str, location: str, map_name: str, name: str, body: dict[str, Any]
) -> dict[str, Any]:  # noqa: E501
    host, matcher = _host(body)
    certs = body.get("certificates", [])
    if not isinstance(certs, list) or not 1 <= len(certs) <= MAX_ENTRY_CERTS:
        raise values.invalid(f"An entry needs 1 to {MAX_ENTRY_CERTS} certificates.")
    full = []
    for item in certs:
        leaf = await _exists_cert(call, project, location, str(item))
        full.append(_full(project, location, CERTS, leaf))
    return {
        "name": _full(project, location, MAPS, map_name, ENTRIES, name),
        "description": str(body.get("description", "")),
        "labels": _labels(body),
        "hostname": host,
        "matcher": matcher,
        "certificates": full,
        "state": "ACTIVE",
        "createTime": values.stamp(call.now),
        "updateTime": values.stamp(call.now),
    }


async def entry_get(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, map_name, name = route.names
    values.check_prefix(caller.network_prefix, map_name)
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session,
        SERVICE,
        project,
        ENTRIES,
        name,
        "certificate map entry",
        location=location,
        parent=map_name,
    )  # noqa: E501
    return dict(row.body)


async def entry_patch(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, map_name, name = route.names
    values.check_prefix(caller.network_prefix, map_name)
    values.check_prefix(caller.network_prefix, name)
    body = _json(call)
    row = await store.must(
        call.session,
        SERVICE,
        project,
        ENTRIES,
        name,
        "certificate map entry",
        location=location,
        parent=map_name,
        lock=True,
    )  # noqa: E501
    merged = {**_entry_view(row.body), **body}
    doc = await _entry_doc(call, project, location, map_name, name, merged)
    doc["createTime"] = row.body.get("createTime", doc["createTime"])
    await store.save(call.session, row, doc, call.now)
    return await _op(call, project, location, "update", doc["name"], doc)


def _entry_view(body: dict[str, Any]) -> dict[str, Any]:
    """The body an entry was made from, for a patch that sends only some of its fields."""
    view = dict(body)
    if view.get("matcher") == "PRIMARY":
        view.pop("hostname", None)
    else:
        view.pop("matcher", None)
    return view


async def entry_delete(call: Call, caller: Caller, route: Route) -> dict[str, Any]:
    project, location, map_name, name = route.names
    values.check_prefix(caller.network_prefix, map_name)
    values.check_prefix(caller.network_prefix, name)
    row = await store.must(
        call.session,
        SERVICE,
        project,
        ENTRIES,
        name,
        "certificate map entry",
        location=location,
        parent=map_name,
        lock=True,
    )  # noqa: E501
    await store.remove(call.session, row)
    return await _op(call, project, location, "delete", row.body["name"], {})


ROUTES: Table = [
    ("GET", "projects/*/locations/*/certificates", cert_list),
    ("POST", "projects/*/locations/*/certificates", cert_create),
    ("GET", "projects/*/locations/*/certificates/*", cert_get),
    ("PATCH", "projects/*/locations/*/certificates/*", cert_patch),
    ("DELETE", "projects/*/locations/*/certificates/*", cert_delete),
    ("GET", "projects/*/locations/*/certificateMaps", map_list),
    ("POST", "projects/*/locations/*/certificateMaps", map_create),
    ("GET", "projects/*/locations/*/certificateMaps/*", map_get),
    ("PATCH", "projects/*/locations/*/certificateMaps/*", map_patch),
    ("DELETE", "projects/*/locations/*/certificateMaps/*", map_delete),
    ("GET", "projects/*/locations/*/certificateMaps/*/certificateMapEntries", entry_list),
    ("POST", "projects/*/locations/*/certificateMaps/*/certificateMapEntries", entry_create),
    ("GET", "projects/*/locations/*/certificateMaps/*/certificateMapEntries/*", entry_get),
    ("PATCH", "projects/*/locations/*/certificateMaps/*/certificateMapEntries/*", entry_patch),
    ("DELETE", "projects/*/locations/*/certificateMaps/*/certificateMapEntries/*", entry_delete),
    *google_certs_dns.ROUTES,
    *google_certs_trust.ROUTES,
]
