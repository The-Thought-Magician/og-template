"""Oracle Functions on our own server: applications, functions, invoke and work requests.

The calls are the cloud's management API under `/20260325`, as the official SDK sends them (see
docs/cloud/compute-oracle.md). The request decides the cloud, so `matches` needs only the prefix.
The whole service answers 503 until ORACLE_FUNCTIONS_ENABLED is true. Handlers take the call, the
caller and the ids of the path, and raise `Refused` to refuse; the transaction is then undone.
Pre-built functions and the pipeline's runtimes have no entries here, so their lists are empty.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from urllib.parse import unquote

from starlette.responses import Response

from app.cloud import auth
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_functions_apps as apps
from app.cloud.compute import oracle_functions_fns as fns
from app.cloud.compute import oracle_functions_invoke as invoke
from app.cloud.compute import oracle_functions_rows as rows
from app.cloud.compute import oracle_functions_work as work

PREFIX = "/20260325/"
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.")
OFF = Refused(
    "ServiceUnavailable",
    "Oracle Functions is off on this server; set ORACLE_FUNCTIONS_ENABLED to true to turn it on.",
    503,
)
Handler = Callable[..., Awaitable[Response]]


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Same shape as the other parts, so the dispatcher can call every part the same way."""
    return raw_path.startswith(PREFIX)


async def answer(call: Call) -> Response:
    if not rows.settings().oracle_functions_enabled:
        raise OFF
    caller = await auth.oracle_caller(call)
    # Split before decoding, so an encoded slash inside an OCID does not start a new segment.
    parts = [unquote(part) for part in call.request.raw_path.split("/")[2:]]
    handler, args = route(call.request.method, parts)
    return await handler(call, caller, *args)


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )


async def _empty_list(call: Call, caller: Caller) -> Response:
    return rows.reply(call, [])


async def _missing(call: Call, caller: Caller, *_: str) -> Response:
    raise rows.MISSING


# Each pattern is a tuple of path segments; `*` takes any one segment, and it is an id.
# A pattern with a fixed segment comes before the `*` pattern that could also match it.
ROUTES: tuple[tuple[tuple[str, ...], dict[str, Handler]], ...] = (
    (("applications",), {"GET": apps.list_apps, "POST": apps.create_app}),
    (
        ("applications", "*"),
        {"GET": apps.get_app, "PUT": apps.update_app, "DELETE": apps.delete_app},
    ),
    (("applications", "*", "actions", "changeCompartment"), {"POST": apps.change_compartment}),
    (("functions",), {"GET": fns.list_functions, "POST": fns.create_function}),
    (
        ("functions", "*"),
        {"GET": fns.get_function, "PUT": fns.update_function, "DELETE": fns.delete_function},
    ),
    (("functions", "*", "actions", "invoke"), {"POST": invoke.invoke_function}),
    (("workRequests",), {"GET": work.list_work}),
    (("workRequests", "*"), {"GET": work.get_work, "DELETE": work.cancel_work}),
    (("workRequests", "*", "errors"), {"GET": work.work_errors}),
    (("workRequests", "*", "logs"), {"GET": work.work_logs}),
    (("functionsRuntimes",), {"GET": _empty_list}),
    (("functionsRuntimes", "*"), {"GET": _missing}),
    (("functionsRuntimeVersions",), {"GET": _empty_list}),
    (("functionsRuntimeVersions", "*"), {"GET": _missing}),
    (("pbfListings", "triggers"), {"GET": _empty_list}),
    (("pbfListings",), {"GET": _empty_list}),
    (("pbfListings", "*"), {"GET": _missing}),
    (("pbfListingVersions",), {"GET": _empty_list}),
    (("pbfListingVersions", "*"), {"GET": _missing}),
)


def route(method: str, parts: list[str]) -> tuple[Handler, tuple[str, ...]]:
    """The operation a path and method name. A path that names nothing here is 404, and a known path
    with another method is 405."""
    for pattern, handlers in ROUTES:
        if len(pattern) != len(parts) or any(
            p not in ("*", s) for p, s in zip(pattern, parts, strict=True)
        ):
            continue
        handler = handlers.get(method)
        if handler is None:
            raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)
        return handler, tuple(s for p, s in zip(pattern, parts, strict=True) if p == "*")
    raise Refused("NotFound", "There is no operation at that path and method.", 404)
