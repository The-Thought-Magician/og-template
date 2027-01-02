"""OCI DevOps: DevOps projects, build pipelines and build stages, in OCI's REST paths under
`/20210630/`.

A call is claimed by its path, and it is signed with OCI's HTTP signature, which
`auth.oracle_caller` checks.
Build runs are refused when they are created: a run builds the code of a repository at a commit, and
this
machine keeps no repositories. The lists of runs are empty, and a run that was never created is not
found.
The objects themselves are kept by oracle_devops_rows.py.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, unquote

from starlette.responses import Response

from app import models
from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import oracle_devops_rows as rows
from app.cloud.compute.settings_oracle_devops import OracleDevopsSettings

PREFIX = "/20210630/"
INTERNAL = Refused("InternalServerError", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
OFF = Refused(
    "ServiceUnavailable",
    "OCI DevOps is off on this server; set ORACLE_DEVOPS_ENABLED to true to turn it on.",
    503,
)
RUN_REFUSED = (
    "A build run needs the code of a repository at a commit, and this machine keeps no "
    "repositories, so the build is refused."
)
NOT_FOUND = "There is no operation at that path and method."
NOT_BODY = "The request body is a JSON object."
LIST_PATHS = {("projects",), ("buildPipelines",), ("buildPipelineStages",), ("buildRuns",)}


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return raw_path.startswith(PREFIX)


def _body(raw: bytes) -> dict[str, Any]:
    if not raw.strip():
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise Refused("InvalidParameter", NOT_BODY, 400) from None
    if not isinstance(parsed, dict):
        raise Refused("InvalidParameter", NOT_BODY, 400)
    return parsed


def _query(raw: str) -> dict[str, str]:
    return {key: values[0] for key, values in parse_qs(raw, keep_blank_values=True).items()}


async def answer(call: Call) -> Response:
    settings = OracleDevopsSettings()
    if not settings.oracle_devops_enabled:
        raise OFF
    caller = await auth.oracle_caller(call)
    key = await call.session.get(models.CloudKey, caller.key_id)
    ctx = rows.Ctx(
        session=call.session,
        now=call.now,
        prefix=key.function_prefix if key is not None else None,
        body=_body(call.request.body) if call.request.method.upper() in ("POST", "PUT") else {},
        query=_query(call.request.query),
        request_id=call.request.request_id,
        limits=settings,
    )
    # Split before decoding, so an encoded slash inside an OCID does not start a new segment.
    parts = tuple(unquote(part) for part in call.request.raw_path.split("/")[2:])
    return await _route(ctx, call.request.method.upper(), parts)


async def _route(ctx: rows.Ctx, method: str, parts: tuple[str, ...]) -> Response:
    if parts in LIST_PATHS:
        return await _collection(ctx, method, parts[0])
    if len(parts) == 2 and parts[0] in (
        "projects",
        "buildPipelines",
        "buildPipelineStages",
        "buildRuns",
    ):
        return await _item(ctx, method, parts[0], parts[1])
    if (
        len(parts) == 4
        and parts[0] == "buildRuns"
        and parts[2:] == ("actions", "cancel")
        and method == "POST"
    ):
        raise rows.missing()
    raise Refused("NotFound", NOT_FOUND, 404)


async def _collection(ctx: rows.Ctx, method: str, name: str) -> Response:
    if method == "GET":
        if name == "buildRuns":
            return rows.reply(ctx.request_id, {"items": []})
        return rows.reply(ctx.request_id, {"items": await _LISTS[name](ctx)})
    if method == "POST":
        if name == "buildRuns":
            raise rows.later(RUN_REFUSED)
        return rows.reply(ctx.request_id, await _CREATES[name](ctx))
    raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)


async def _item(ctx: rows.Ctx, method: str, name: str, ocid: str) -> Response:
    if name == "buildRuns":
        if method in ("GET", "PUT"):
            raise rows.missing()
        raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)
    handlers = _ITEMS[name]
    if method == "GET":
        return rows.reply(ctx.request_id, await handlers["get"](ctx, ocid))
    if method == "PUT":
        return rows.reply(ctx.request_id, await handlers["update"](ctx, ocid))
    if method == "DELETE":
        await handlers["delete"](ctx, ocid)
        return Response(status_code=204, headers={"opc-request-id": ctx.request_id})
    raise Refused("MethodNotAllowed", "This operation does not take that method.", 405)


_LISTS = {
    "projects": rows.list_projects,
    "buildPipelines": rows.list_pipelines,
    "buildPipelineStages": rows.list_stages,
}
_CREATES = {
    "projects": rows.create_project,
    "buildPipelines": rows.create_pipeline,
    "buildPipelineStages": rows.create_stage,
}
_ITEMS = {
    "projects": {
        "get": rows.get_project,
        "update": rows.update_project,
        "delete": rows.delete_project,
    },
    "buildPipelines": {
        "get": rows.get_pipeline,
        "update": rows.update_pipeline,
        "delete": rows.delete_pipeline,
    },
    "buildPipelineStages": {
        "get": rows.get_stage,
        "update": rows.update_stage,
        "delete": rows.delete_stage,
    },
}


def render(refused: Refused, request_id: str) -> Response:
    body = {"code": refused.code, "message": refused.message}
    return Response(
        json.dumps(body),
        refused.status,
        headers={"opc-request-id": request_id},
        media_type="application/json",
    )
