"""The one google.longrunning.Operations service of this server, for the operations of every gRPC
part: Firestore's admin operations, the API Gateway and Certificate Manager operations (v1), and
the Cloud Run operations (v2).

A gRPC server takes one handler per service name, so the parts do not serve this service
themselves. A call is claimed by each part whose REST door would answer the same call under that
part's own Host name (its `matches`), and the claiming parts are asked in order: the first that
answers gives the reply. When none answers, the first refusal that is not NOT_FOUND is raised,
else NOT_FOUND. ListOperations of a location is answered by the first part that claims it, so a
location's list shows that part's operations only; the REST door lists the rest. WaitOperation has
no REST door anywhere, so it is refused as UNIMPLEMENTED before any part is asked.
"""

import re
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import quote, urlencode

import grpc
from google.protobuf import json_format
from google.protobuf.message import Message
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.cloud.call import Refused
from app.cloud.compute import (
    google_containers,
    google_functions,
    grpc_google_build,
    grpc_google_functions,
)
from app.cloud.compute import grpc_google as compute_grpc
from app.cloud.grpc import calls, firestore, rest
from app.cloud.network import google as network
from app.cloud.network import grpc_google as network_grpc
from app.config import Settings

# Whether a part claims a gRPC call: the gRPC path and its body.
Claim = Callable[[str, Mapping[str, Any]], bool]
# The class of each Any field of an operation's JSON reply, as the part names it.
Pack = Callable[[Mapping[str, Any]], dict[str, type[Message]]]
# A part's claim, its invoke for a gRPC path, and its Any packing.
Owner = tuple[Claim, calls.Invoke, Pack]
FIRESTORE_OPERATION = re.compile(r"^projects/[^/]+/databases/[^/]+/operations/[^/]+$")
FIRESTORE_PARENT = re.compile(r"^projects/[^/]+/databases/[^/]+$")
NOT_FOUND = Refused("NOT_FOUND", "No operation has this name on this machine.", 404)
WAIT = Refused(
    "UNIMPLEMENTED",
    "Waiting for an operation is not built on this machine: poll GetOperation instead.",
    501,
)


def _form(version: str) -> rest.Form:
    """The REST call of each operations method of a part whose REST door is at `version`. The
    WaitOperation method never gets here: grpc_handlers refuses it first."""

    def form(path: str, body: Mapping[str, Any]) -> tuple[str, str, str, dict[str, Any]]:
        method = path.rsplit("/", 1)[1]
        base = f"/{version}/{quote(str(body.get('name', '')), safe='/')}"
        if method == "GetOperation":
            return "GET", base, "", {}
        if method == "DeleteOperation":
            return "DELETE", base, "", {}
        if method == "CancelOperation":
            return "POST", f"{base}:cancel", "", {}
        keys = ("pageSize", "pageToken", "filter")
        query = urlencode({key: body[key] for key in keys if body.get(key)})
        return "GET", f"{base}/operations", query, {}

    return form


def _claim_part(
    form: rest.Form, matches: Callable[[str, str, Mapping[str, str]], bool], api: str
) -> Claim:
    """A claim by the part's own `matches`: the REST call the gRPC call means, under the Host of
    the part's API, as the REST door would see it."""

    def claim(path: str, body: Mapping[str, Any]) -> bool:
        _, raw_path, query, _ = form(path, body)
        return matches(raw_path, query, {"host": f"{api}.localhost"})

    return claim


def _claim_firestore(path: str, body: Mapping[str, Any]) -> bool:
    """Firestore's own operations, and the lists of a database's operations."""
    name = str(body.get("name", ""))
    return FIRESTORE_OPERATION.match(name) is not None or FIRESTORE_PARENT.match(name) is not None


def _owners(sessions: async_sessionmaker[AsyncSession], settings: Settings) -> list[Owner]:
    """The parts that answer operations, in the order they are asked."""
    network_form = _form("v1")
    run_form = _form("v2")
    return [
        (
            _claim_firestore,
            firestore.ports(sessions, settings).run,
            firestore.packed_of,
        ),
        (
            _claim_part(network_form, network.matches, "apigateway"),
            rest.invoke(
                sessions,
                settings,
                network_form,
                network.answer,
                store=network.STORE,
                internal=network.INTERNAL,
            ),
            network_grpc.packed_of,
        ),
        (
            _claim_part(_form("v2"), google_functions.matches, "cloudfunctions"),
            rest.invoke(
                sessions,
                settings,
                _form("v2"),
                google_functions.answer,
                store=google_functions.STORE,
                internal=google_functions.INTERNAL,
            ),
            grpc_google_functions.packed_of,
        ),
        (
            _claim_part(_form("v1"), google_functions.matches, "cloudbuild"),
            rest.invoke(
                sessions,
                settings,
                _form("v1"),
                google_functions.answer,
                store=google_functions.STORE,
                internal=google_functions.INTERNAL,
            ),
            grpc_google_build.packed_of,
        ),
        (
            _claim_part(run_form, google_containers.matches, "run"),
            rest.invoke(
                sessions,
                settings,
                run_form,
                google_containers.answer,
                store=google_containers.STORE,
                internal=google_containers.INTERNAL,
            ),
            compute_grpc.packed_of,
        ),
    ]


async def _answer(
    owners: list[Owner], path: str, metadata: Mapping[str, str], body: dict[str, Any]
) -> tuple[dict[str, Any], Pack]:
    """The first claiming part that answers gives the reply and its packing; see the docstring."""
    if path.endswith("/WaitOperation"):
        raise WAIT
    refusal: Refused | None = None
    for claim, invoke, pack in owners:
        if not claim(path, body):
            continue
        try:
            return await invoke(path, metadata, body), pack
        except Refused as refused:
            if refusal is None or refusal.code == "NOT_FOUND":
                refusal = refused
    raise refusal or NOT_FOUND


def _handler(method: calls.Method, owners: list[Owner]) -> grpc.RpcMethodHandler:
    """One operations method: its request is the JSON the parts get, and the reply is built with
    the Any fields packed as the part that answered names them."""

    async def call(request: Message, context: grpc.aio.ServicerContext) -> Message:
        metadata = {
            key.lower(): value
            for key, value in (context.invocation_metadata() or ())
            if isinstance(value, str)
        }
        try:
            reply, pack = await _answer(
                owners, method.path, metadata, json_format.MessageToDict(request)
            )
        except Refused as refused:
            await context.abort(calls.status_of(refused), refused.message)
        return rest.message_of(reply, method.response, pack(reply))

    return grpc.unary_unary_rpc_method_handler(
        call,
        request_deserializer=method.request.FromString,
        response_serializer=method.response.SerializeToString,
    )


def grpc_handlers(
    sessions: async_sessionmaker[AsyncSession], settings: Settings
) -> list[grpc.GenericRpcHandler]:
    """The one handler of google.longrunning.Operations, for every part's operations."""
    owners = _owners(sessions, settings)
    handlers = {
        method.path.rsplit("/", 1)[1]: _handler(method, owners)
        for method in firestore.operations_methods()
    }
    return [grpc.method_handlers_generic_handler(firestore.OPERATIONS, handlers)]
