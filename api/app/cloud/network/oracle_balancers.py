"""Load Balancing's load balancers, listeners and hostnames, as Oracle's calls shape them. A load
balancer is a name with listeners on ports, which forward to its backend sets (oracle_sets.py). The
proxy serves each listener on its own port on 127.0.0.1 (oracle_proxy.py).

A listener speaks HTTP only, and a hostname is a plain name, not a wildcard. Subnets and shapes are
stored as Oracle sends them, because the calls need them, but nothing here uses them. Not built,
and refused with a sentence: TLS, path routes, rule sets, routing policies, SSL cipher suites,
load balancer certificates, ICMP and network security groups, the reserved IPs and the shape
change."""

import re
from typing import Any

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.network import oracle_common as common
from app.cloud.network.oracle_backends import backend_set_doc
from app.cloud.network.settings_oracle import oracle_network_settings
from app.cloud.network.tables_oracle import NetworkOracleBalancer
from app.cloud.topics.oracle_shape import (
    Req,
    conflict,
    dict_of,
    invalid,
    new_id,
    not_found,
    refuse_sorting,
    reply,
    stamp,
    tags_of,
    text_of,
)

SWITCH = ("oracle_network_balancers_enabled", "ORACLE_NETWORK_BALANCERS_ENABLED")
BALANCER_OPTIONS = (
    "icmpBackendSetNames",
    "networkSecurityGroupIds",
    "reservedIps",
    "ipv6SubnetCidr",
    "certificates",
    "sslCipherSuites",
    "pathRouteSets",
    "routingPolicies",
    "ruleSets",
)
BALANCER_OPTIONS_SENTENCE = (
    "Reserved IPs, certificates, SSL cipher suites, path routes, routing policies, rule sets, "
    "ICMP and security groups"
)
LISTENER_OPTIONS = (
    "pathRouteSetName",
    "sslConfiguration",
    "connectionConfiguration",
    "ruleSetNames",
    "routingPolicyName",
)
LISTENER_OPTIONS_SENTENCE = (
    "Listener paths, TLS, connection settings, rule sets and routing policies"
)
LABEL = r"[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?"
HOST = re.compile(rf"^(?=.{{1,253}}$)({LABEL}\.)+{LABEL}$")
MAX_LISTENERS = 50
MAX_HOSTNAMES = 50
Doc = dict[str, Any]


def _local() -> bool:
    return oracle_network_settings().oracle_network_local_targets


def _dns_name(tail: str) -> str:
    return f"lb-{tail}.{oracle_network_settings().oracle_network_host_suffix}"


def hostname_doc(name: str, raw: Any) -> Doc:
    """A hostname: a plain name, lower case, that the listeners may name."""
    if not isinstance(raw, dict):
        raise invalid("A hostname must be an object.")
    host = raw.get("hostname")
    if not isinstance(host, str) or not HOST.fullmatch(host.strip().lower()):
        raise invalid("A hostname must be a plain domain name, without a wildcard.")
    return {"name": name, "hostname": host.strip().lower()}


def listener_doc(name: str, raw: Any, doc: Doc) -> Doc:
    """A listener as it is stored, checked against the backend sets and hostnames of its
    balancer."""
    if not isinstance(raw, dict):
        raise invalid("A listener must be an object.")
    common.refuse_fields(raw, LISTENER_OPTIONS, LISTENER_OPTIONS_SENTENCE)
    protocol = raw.get("protocol", "HTTP")
    if protocol != "HTTP":
        raise common.not_built(f"The {protocol} protocol")
    port = raw.get("port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise invalid("The port of a listener must be from 1 to 65535.")
    default = raw.get("defaultBackendSetName")
    # A value that is not a text is a 400, not an error while looking it up in the sets.
    if not isinstance(default, str) or default not in doc.get("backendSets", {}):
        raise invalid("The defaultBackendSetName must name a backend set of this balancer.")
    names = common.text_list(raw.get("hostnameNames"), "hostnameNames", MAX_HOSTNAMES)
    for each in names:
        if each not in doc.get("hostnames", {}):
            raise invalid(f"There is no hostname named {each} on this balancer.")
    return {
        "name": name,
        "port": port,
        "protocol": "HTTP",
        "defaultBackendSetName": default,
        "hostnameNames": names,
    }


def _maps(body: dict[str, Any], doc: Doc) -> None:
    """Fills the maps of a new balancer from its create details: hostnames, backend sets, then
    listeners, because a listener names both."""
    hostnames = dict_of(body, "hostnames")
    if len(hostnames) > MAX_HOSTNAMES:
        raise invalid(f"A balancer holds at most {MAX_HOSTNAMES} hostnames.")
    doc["hostnames"] = {name: hostname_doc(name, raw) for name, raw in hostnames.items()}
    sets = dict_of(body, "backendSets")
    doc["backendSets"] = {name: backend_set_doc(name, raw, _local()) for name, raw in sets.items()}
    listeners = dict_of(body, "listeners")
    if len(listeners) > MAX_LISTENERS:
        raise invalid(f"A balancer holds at most {MAX_LISTENERS} listeners.")
    doc["listeners"] = {name: listener_doc(name, raw, doc) for name, raw in listeners.items()}


def _balancer_doc(req: Req, body: Doc, lb_id: str) -> Doc:
    name = common.display_name(body, required=True)
    compartment = text_of(body, "compartmentId", required=True)
    shape = text_of(body, "shapeName", required=True)
    common.refuse_fields(body, BALANCER_OPTIONS, BALANCER_OPTIONS_SENTENCE)
    if body.get("isDeleteProtectionEnabled") or body.get("isRequestIdEnabled"):
        raise common.not_built("Delete protection and request ids")
    if body.get("ipMode") not in (None, "IPV4"):
        raise common.not_built("IPv6 balancers")
    subnets = common.text_list(body.get("subnetIds"), "subnetIds", 16)
    freeform, defined = tags_of(body)
    now = stamp(req.now)
    doc: Doc = {
        "id": lb_id,
        "displayName": name,
        "compartmentId": compartment,
        "dnsName": _dns_name(lb_id.rsplit(".", 1)[-1][-12:]),
        "shapeName": shape,
        "shapeDetails": dict_of(body, "shapeDetails"),
        "isPrivate": bool(body.get("isPrivate", False)),
        "isDeleteProtectionEnabled": False,
        "isRequestIdEnabled": False,
        "subnetIds": subnets,
        "ipAddresses": [],
        "timeCreated": now,
        "lifecycleState": "ACTIVE",
        "freeformTags": freeform,
        "definedTags": defined,
        "systemTags": {},
    }
    _maps(body, doc)
    return doc


async def _balancer(req: Req, lb_id: str, *, lock: bool = False) -> NetworkOracleBalancer:
    model = NetworkOracleBalancer
    if lock:
        return await common.find_locked(req.session, model, req.scope, lb_id, req.who)
    return await common.find(req.session, model, req.scope, lb_id, req.who)


async def _refuse_taken(req: Req, name: str, own: str) -> None:
    """A second balancer of this name is refused; the row of the balancer itself does not count."""
    taken = await req.session.execute(
        select(NetworkOracleBalancer.id).where(
            NetworkOracleBalancer.tenancy == req.scope,
            NetworkOracleBalancer.name == name,
            NetworkOracleBalancer.id != own,
        )
    )
    if taken.first() is not None:
        raise conflict("A load balancer with this displayName already exists.")


async def create_load_balancer(req: Req) -> Response:
    common.switched_on(*SWITCH)
    common.refuse_outside(req.who, common.display_name(req.body, required=True))
    lb_id = new_id("loadbalancer")
    doc = _balancer_doc(req, req.body, lb_id)
    await _refuse_taken(req, str(doc["displayName"]), "")
    req.session.add(
        NetworkOracleBalancer(id=lb_id, tenancy=req.scope, name=str(doc["displayName"]), doc=doc)
    )
    await req.session.flush()
    work_id = await common.work(req.session, req, "CREATE_LOAD_BALANCER", lb_id)
    return reply(req, 202, doc, {"opc-work-request-id": work_id})


async def get_load_balancer(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    return reply(req, 200, row.doc)


async def list_load_balancers(req: Req) -> Response:
    common.switched_on(*SWITCH)
    refuse_sorting(req)
    rows = await req.session.execute(
        select(NetworkOracleBalancer).where(NetworkOracleBalancer.tenancy == req.scope)
    )
    found = [
        row for row in rows.scalars() if _matches(req, row.doc) and common.may(req.who, row.name)
    ]
    shown, headers = common.page_of(req, found, lambda row: row.id)
    return reply(req, 200, [row.doc for row in shown], headers)


def _matches(req: Req, doc: Doc) -> bool:
    """The filters of a list: compartment, name and state, when the call sends them."""
    for query, field in (("compartmentId", "compartmentId"), ("displayName", "displayName")):
        if query in req.query and doc.get(field) != req.query[query]:
            return False
    state = req.query.get("lifecycleState")
    return state is None or doc.get("lifecycleState") == state


async def update_load_balancer(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    body = req.body
    common.refuse_fields(body, BALANCER_OPTIONS, BALANCER_OPTIONS_SENTENCE)
    common.refuse_fields(body, ("isRequestIdEnabled", "requestIdHeader"), "Request ids")
    doc = dict(row.doc)
    if "displayName" in body:
        name = common.display_name(body, required=True)
        common.refuse_outside(req.who, name)
        await _refuse_taken(req, name, row.id)
        doc["displayName"] = name
        row.name = name
    if body.get("isDeleteProtectionEnabled") not in (None, False):
        raise common.not_built("Delete protection")
    work_id = await common.work(req.session, req, "UPDATE_LOAD_BALANCER", row.id)
    row.doc = doc
    return reply(req, 202, doc, {"opc-work-request-id": work_id})


async def delete_load_balancer(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    await req.session.delete(row)
    await req.session.flush()
    work_id = await common.work(req.session, req, "DELETE_LOAD_BALANCER", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def change_load_balancer_compartment(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    doc["compartmentId"] = text_of(req.body, "compartmentId", required=True)
    row.doc = doc
    work_id = await common.work(req.session, req, "CHANGE_LOAD_BALANCER_COMPARTMENT", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def update_shape(req: Req) -> Response:
    common.switched_on(*SWITCH)
    raise common.not_built("Changing the shape of a load balancer")


async def create_listener(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = common.sub_name(req.body, "name")
    if name in doc["listeners"]:
        raise conflict("A listener with this name already exists.")
    if len(doc["listeners"]) >= MAX_LISTENERS:
        raise invalid(f"A balancer holds at most {MAX_LISTENERS} listeners.")
    doc["listeners"] = {**doc["listeners"], name: listener_doc(name, req.body, doc)}
    row.doc = doc
    work_id = await common.work(req.session, req, "CREATE_LISTENER", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def update_listener(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["listenerName"]
    if name not in doc["listeners"]:
        raise not_found()
    doc["listeners"] = {**doc["listeners"], name: listener_doc(name, req.body, doc)}
    row.doc = doc
    work_id = await common.work(req.session, req, "UPDATE_LISTENER", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def delete_listener(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["listenerName"]
    if name not in doc["listeners"]:
        raise not_found()
    doc["listeners"] = {key: value for key, value in doc["listeners"].items() if key != name}
    row.doc = doc
    work_id = await common.work(req.session, req, "DELETE_LISTENER", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def create_hostname(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = common.sub_name(req.body, "name")
    if name in doc["hostnames"]:
        raise conflict("A hostname with this name already exists.")
    if len(doc["hostnames"]) >= MAX_HOSTNAMES:
        raise invalid(f"A balancer holds at most {MAX_HOSTNAMES} hostnames.")
    doc["hostnames"] = {**doc["hostnames"], name: hostname_doc(name, req.body)}
    row.doc = doc
    work_id = await common.work(req.session, req, "CREATE_HOSTNAME", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def get_hostname(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    name = req.args["name"]
    if name not in row.doc["hostnames"]:
        raise not_found()
    return reply(req, 200, row.doc["hostnames"][name])


async def update_hostname(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["name"]
    if name not in doc["hostnames"]:
        raise not_found()
    doc["hostnames"] = {**doc["hostnames"], name: hostname_doc(name, req.body)}
    row.doc = doc
    work_id = await common.work(req.session, req, "UPDATE_HOSTNAME", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def delete_hostname(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["name"]
    if name not in doc["hostnames"]:
        raise not_found()
    if any(name in item.get("hostnameNames", []) for item in doc["listeners"].values()):
        raise conflict("A listener still uses this hostname.")
    doc["hostnames"] = {key: value for key, value in doc["hostnames"].items() if key != name}
    row.doc = doc
    work_id = await common.work(req.session, req, "DELETE_HOSTNAME", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def list_hostnames(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    return reply(req, 200, list(row.doc["hostnames"].values()))
