"""Load balancer backend sets and their backends, as Oracle's calls shape them. The documents are
built and checked in oracle_backends.py; this file reads the request, writes the balancer's
document under its row lock, and refreshes the proxy's routing after each change.

A backend's address is its name, so a backend cannot change its address: it is deleted and made
again. A backend set that a listener uses cannot be deleted. The health checker is stored as sent,
but no health check runs here, and the health reports are refused by the route table (oracle.py)."""

from typing import Any

from starlette.responses import Response

from app.cloud.network import oracle_common as common
from app.cloud.network.oracle_backends import backend_doc, backend_set_doc
from app.cloud.network.oracle_balancers import _balancer, _local
from app.cloud.topics.oracle_shape import Req, conflict, invalid, not_found, reply

Doc = dict[str, Any]
SWITCH = ("oracle_network_balancers_enabled", "ORACLE_NETWORK_BALANCERS_ENABLED")


def _set(doc: Doc, name: str) -> Doc:
    found = doc["backendSets"].get(name)
    if found is None:
        raise not_found()
    return found


def _users(doc: Doc, name: str) -> bool:
    return any(item["defaultBackendSetName"] == name for item in doc["listeners"].values())


async def create_backend_set(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = common.sub_name(req.body, "name")
    if name in doc["backendSets"]:
        raise conflict("A backend set with this name already exists.")
    doc["backendSets"] = {**doc["backendSets"], name: backend_set_doc(name, req.body, _local())}
    row.doc = doc
    work_id = await common.work(req.session, req, "CREATE_BACKEND_SET", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def get_backend_set(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    return reply(req, 200, _set(row.doc, req.args["backendSetName"]))


async def list_backend_sets(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    return reply(req, 200, list(row.doc["backendSets"].values()))


async def update_backend_set(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["backendSetName"]
    stored = _set(doc, name)
    fresh = backend_set_doc(name, req.body, _local())
    # An update names only what it changes: backends and health checker not sent stay as they are.
    if "backends" not in req.body:
        fresh["backends"] = stored["backends"]
    if "healthChecker" not in req.body:
        fresh["healthChecker"] = stored["healthChecker"]
    doc["backendSets"] = {**doc["backendSets"], name: fresh}
    row.doc = doc
    work_id = await common.work(req.session, req, "UPDATE_BACKEND_SET", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def delete_backend_set(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["backendSetName"]
    _set(doc, name)
    if _users(doc, name):
        raise conflict("A listener still uses this backend set.")
    doc["backendSets"] = {key: value for key, value in doc["backendSets"].items() if key != name}
    row.doc = doc
    work_id = await common.work(req.session, req, "DELETE_BACKEND_SET", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def get_health_checker(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    return reply(req, 200, _set(row.doc, req.args["backendSetName"])["healthChecker"])


async def update_health_checker(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["backendSetName"]
    stored = dict(_set(doc, name))
    stored["healthChecker"] = dict(req.body)
    doc["backendSets"] = {**doc["backendSets"], name: stored}
    row.doc = doc
    work_id = await common.work(req.session, req, "UPDATE_HEALTH_CHECKER", row.id)
    return reply(req, 202, stored["healthChecker"], {"opc-work-request-id": work_id})


async def create_backend(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["backendSetName"]
    backend_set = dict(_set(doc, name))
    stored = backend_doc(req.body, _local())
    if any(item["name"] == stored["name"] for item in backend_set["backends"]):
        raise conflict("A backend with this address already exists in the set.")
    backend_set["backends"] = [*backend_set["backends"], stored]
    doc["backendSets"] = {**doc["backendSets"], name: backend_set}
    row.doc = doc
    work_id = await common.work(req.session, req, "CREATE_BACKEND", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def get_backend(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    backend_set = _set(row.doc, req.args["backendSetName"])
    for item in backend_set["backends"]:
        if item["name"] == req.args["backendName"]:
            return reply(req, 200, item)
    raise not_found()


async def list_backends(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"])
    return reply(req, 200, _set(row.doc, req.args["backendSetName"])["backends"])


async def update_backend(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["backendSetName"]
    backend_set = dict(_set(doc, name))
    current = req.args["backendName"]
    found = [item for item in backend_set["backends"] if item["name"] == current]
    if not found:
        raise not_found()
    # An update names only options. The address is the stored one, so a different one is refused
    # rather than kept and ignored.
    for field in ("ipAddress", "port"):
        if field in req.body and req.body[field] != found[0][field]:
            raise invalid("A backend's address cannot change: delete it and make it again.")
    merged = {**req.body, "ipAddress": found[0]["ipAddress"], "port": found[0]["port"]}
    stored = backend_doc(merged, _local())
    backend_set["backends"] = [
        stored if item["name"] == current else item for item in backend_set["backends"]
    ]
    doc["backendSets"] = {**doc["backendSets"], name: backend_set}
    row.doc = doc
    work_id = await common.work(req.session, req, "UPDATE_BACKEND", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})


async def delete_backend(req: Req) -> Response:
    common.switched_on(*SWITCH)
    row = await _balancer(req, req.args["loadBalancerId"], lock=True)
    doc = dict(row.doc)
    name = req.args["backendSetName"]
    backend_set = dict(_set(doc, name))
    current = req.args["backendName"]
    kept = [item for item in backend_set["backends"] if item["name"] != current]
    if len(kept) == len(backend_set["backends"]):
        raise not_found()
    backend_set["backends"] = kept
    doc["backendSets"] = {**doc["backendSets"], name: backend_set}
    row.doc = doc
    work_id = await common.work(req.session, req, "DELETE_BACKEND", row.id)
    return reply(req, 202, None, {"opc-work-request-id": work_id})
