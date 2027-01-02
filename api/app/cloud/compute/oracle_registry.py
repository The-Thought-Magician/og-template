"""OCIR management calls (Oracle's Artifacts service, `/20160918/container/`): the routes, the
sign-in and the error shape.

The data plane of the registry (`/v2/`) is answered by registry_oci.py. The management calls here
read and write the
same repository rows. Every call is signed (`auth.oracle_caller`), and the error shape is Oracle's:
a JSON body with
`code` and `message`, and the header `opc-request-id`. A call this machine does not build is refused
by name.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from urllib.parse import parse_qsl, unquote

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_registry_calls as calls
from app.cloud.topics.oracle_shape import Req, decode_json, invalid

PREFIX = "/20160918/container"
OFF = "OCIR management calls are off on this machine: set ORACLE_REGISTRY_ENABLED=true to use them."
NOT_BUILT = {
    "imageSignatures": "Image signatures",
    "lookupContainerImageByUri": "Looking up an image by its URI",
    "restore": "Restoring a deleted image",
    "removeVersion": "Removing a version of an image",
    "containerImageSignatures": "Image signatures",
}
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
REPO = re.compile(r"/repositories/(?P<id>[^/]+)")
IMAGE = re.compile(r"/images/(?P<id>[^/]+)")


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path == PREFIX or raw_path.startswith(PREFIX + "/")


def _query(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for name, value in parse_qsl(text, keep_blank_values=True):
        if name in found:
            raise invalid("A query parameter is repeated.")
        found[name] = value
    return found


def _not_built(path: str) -> Refused | None:
    for word, what in NOT_BUILT.items():
        if word in path:
            return Refused("InvalidParameter", f"{what} is not built in this server.", 400)
    return None


async def answer(call: Call) -> Response:
    if not calls.settings().oracle_registry_enabled:
        raise Refused("InvalidParameter", OFF, 400)
    request = call.request
    path = unquote(request.raw_path[len(PREFIX) :])
    refused = _not_built(path)
    if refused is not None:
        raise refused
    who = await auth.oracle_caller(call)
    body = decode_json(request.body) if request.method in ("POST", "PUT") else {}
    req = Req(call, who, {}, _query(request.query), body)
    handler = _route(request.method, path, req)
    if handler is None:
        raise Refused("NotFound", "There is no such operation.", 404)
    return await handler()


def _route(method: str, path: str, req: Req) -> Callable[[], Awaitable[Response]] | None:
    """The handler of one route, as a coroutine factory, or None when no route of this machine
    matches."""
    if path == "/repositories":
        if method == "POST":
            return lambda: calls.create(req)
        if method == "GET":
            return lambda: calls.list_(req)
        return None
    repo = REPO.fullmatch(path)
    if repo is not None:
        ocid = repo.group("id")
        if method == "GET":
            return lambda: calls.get(req, ocid)
        if method == "PUT":
            return lambda: calls.update(req, ocid)
        if method == "DELETE":
            return lambda: calls.delete(req, ocid)
        return None
    if (
        path.startswith("/repositories/")
        and path.endswith("/actions/changeCompartment")
        and method == "POST"
    ):
        ocid = path[len("/repositories/") : -len("/actions/changeCompartment")]
        return lambda: calls.change_compartment(req, ocid)
    if path == "/images" and method == "GET":
        return lambda: calls.list_images(req)
    image = IMAGE.fullmatch(path)
    if image is not None:
        ocid = image.group("id")
        if method == "GET":
            return lambda: calls.get_image(req, ocid)
        if method == "DELETE":
            return lambda: calls.delete_image(req, ocid)
        return None
    if path == "/configuration":
        if method == "GET":
            return lambda: calls.configuration(req)
        if method == "PUT":
            return lambda: calls.update_configuration(req)
    return None


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )
