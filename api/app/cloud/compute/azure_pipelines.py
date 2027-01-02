"""Azure Pipelines: the build API of Azure DevOps, in its own REST paths, under
`/{organization}/{project}/_apis/build`.

The official client first asks `OPTIONS /{organization}/_apis` for the list of locations (see
azure_pipelines_locations.py), then calls each route with a Basic sign-in: the key's ID as the user
name,
and the key's secret as the password, the same secret that the Azure sign-in checks. A call is
claimed by its
path alone. Builds run only when the Azure settings and the container driver are both on; until then
every
call is refused with a plain sentence.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs, unquote

from cryptography.fernet import InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import JSONResponse, PlainTextResponse, Response

from app import models
from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import azure_pipelines_areas as areas
from app.cloud.compute import azure_pipelines_builds as builds
from app.cloud.compute import azure_pipelines_defs as defs
from app.cloud.compute import azure_pipelines_json as j
from app.cloud.compute import azure_pipelines_locations as locations
from app.cloud.compute.settings_azure_pipelines import AzurePipelinesSettings
from app.cloud.containers.client import require_on
from app.cloud.containers.errors import ContainerError
from app.cloud.containers.settings_containers import ContainerSettings

INTERNAL = Refused("InternalServerError", "Azure Pipelines failed. Try again.", 500)
STORE = Refused("ValidationException", "A value holds a character that cannot be stored.", 400)
OFF = (
    "Azure Pipelines builds are off on this machine: set AZURE_PIPELINES_ENABLED=true and "
    "CLOUD_RUN_CONTAINERS=true."
)
NOT_SERVED = "This Azure DevOps call is not served on this machine."
SIGN_IN = "Send the key's ID as the user name and its secret as the password, with Basic sign-in."
CHANGE_METHODS = ("POST", "PUT", "PATCH")
UNKNOWN_BODY = "The request body is not JSON."


def _parts(raw_path: str) -> list[str] | None:
    """The segments after the leading slash, percent-decoded. None when the path is not of Azure's
    two shapes."""
    body = [unquote(part) for part in raw_path.split("/")][1:]
    if len(body) == 2 and body[1] == "_apis" and body[0]:
        return body
    if len(body) >= 4 and body[2] == "_apis" and body[3] == "build" and body[0] and body[1]:
        return body
    if len(body) == 3 and body[1] == "_apis" and body[2] == areas.SEGMENT and body[0]:
        return body
    return None


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    return _parts(raw_path) is not None


def _int(value: str, what: str) -> int:
    try:
        return int(value)
    except ValueError:
        raise j.bad(f"{what} is a whole number.") from None


def _query(raw: str) -> dict[str, str]:
    """The first value of each name. api-version is read as the client's version, which the
    locations already settled."""
    return {
        key: values[0]
        for key, values in parse_qs(raw, keep_blank_values=True).items()
        if key != "api-version"
    }


def _body(raw: bytes) -> Any:
    if not raw.strip():
        return None
    try:
        return json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        raise j.bad(UNKNOWN_BODY) from None


async def devops_key(
    session: AsyncSession, settings: Any, headers: Mapping[str, str]
) -> models.CloudKey:
    """The key of a Basic sign-in: its ID as the user name, and its secret as the password. Anything
    else is unauthorized."""
    header = headers.get("authorization", "")
    if not header.lower().startswith("basic "):
        raise Refused("UnauthorizedRequestException", SIGN_IN, 401)
    try:
        user, _, password = (
            base64.b64decode(header[6:].strip(), validate=True).decode("utf-8").partition(":")
        )
    except (binascii.Error, ValueError, UnicodeDecodeError):
        raise Refused("UnauthorizedRequestException", SIGN_IN, 401) from None
    key = await session.get(models.CloudKey, user)
    if key is None or key.cloud != "azure" or key.secret is None:
        raise Refused(
            "UnauthorizedRequestException", "The key is not known or is not an Azure key.", 401
        )
    try:
        stored = auth.box(auth.server_secret(settings)).decrypt(key.secret)
    except InvalidToken:
        raise Refused(
            "UnauthorizedRequestException", "This key was made with another CLOUD_SECRET.", 401
        ) from None
    if not hmac.compare_digest(password.encode("utf-8"), stored):
        raise Refused("UnauthorizedRequestException", "The key's secret is not right.", 401)
    return key


def _ensure_on(settings: AzurePipelinesSettings) -> None:
    """Refused with a plain sentence while builds are off, before any key or socket is looked at."""
    if not settings.azure_pipelines_enabled:
        raise j.later(OFF)
    try:
        require_on(ContainerSettings())
    except ContainerError as error:
        raise j.later(error.message) from None


async def answer(call: Call) -> Response:
    settings = AzurePipelinesSettings()
    _ensure_on(settings)
    parts = _parts(call.request.raw_path)
    if parts is None:
        raise j.missing("The path")
    organization = parts[0]
    method = call.request.method.upper()
    if len(parts) == 2:
        if method != "OPTIONS" and method != "GET":
            raise j.later(NOT_SERVED)
        await devops_key(call.session, call.settings, call.request.headers)
        return JSONResponse(locations.options_body())
    if len(parts) == 3:
        if method != "GET":
            raise j.later(NOT_SERVED)
        await devops_key(call.session, call.settings, call.request.headers)
        return JSONResponse(areas.areas_body())
    key = await devops_key(call.session, call.settings, call.request.headers)
    project, rest = parts[1], parts[4:]
    ask = j.Ask(
        session=call.session,
        app=call.settings,
        settings=settings,
        organization=organization,
        project=project,
        key_id=key.id,
        prefix=key.function_prefix,
        now=call.now,
        body=_body(call.request.body) if method in CHANGE_METHODS else None,
        query=_query(call.request.query),
    )
    return await _route(ask, method, rest)


async def _route(ask: j.Ask, method: str, rest: list[str]) -> Response:
    """The routes of the build API this machine serves. Anything else is refused with the cloud's
    own error."""
    if rest[:1] == ["definitions"]:
        return await _definitions(ask, method, rest[1:])
    if rest[:1] == ["builds"]:
        return await _builds(ask, method, rest[1:])
    raise j.later(NOT_SERVED)


async def _definitions(ask: j.Ask, method: str, rest: list[str]) -> Response:
    if not rest:
        if method == "GET":
            return JSONResponse(await defs.list_(ask))
        if method == "POST":
            return JSONResponse(await defs.create(ask))
    elif len(rest) == 1:
        definition_id = _int(rest[0], "The definition")
        if method == "GET":
            return JSONResponse(await defs.get(ask, definition_id))
        if method == "PUT":
            return JSONResponse(await defs.update(ask, definition_id))
        if method == "DELETE":
            await defs.delete(ask, definition_id)
            return Response(status_code=204)
    raise j.later(NOT_SERVED)


async def _builds(ask: j.Ask, method: str, rest: list[str]) -> Response:
    if not rest:
        if method == "GET":
            return JSONResponse(await builds.list_(ask))
        if method == "POST":
            return JSONResponse(await builds.queue(ask))
        raise j.later(NOT_SERVED)
    build_id = _int(rest[0], "The build")
    if len(rest) == 1:
        if method == "GET":
            return JSONResponse(await builds.get(ask, build_id))
        if method == "PATCH":
            return JSONResponse(await builds.update(ask, build_id))
        if method == "DELETE":
            await builds.delete(ask, build_id)
            return Response(status_code=204)
    elif rest[1] == "logs" and method == "GET":
        if len(rest) == 2:
            return JSONResponse(await builds.logs(ask, build_id))
        if len(rest) == 3:
            return PlainTextResponse(
                await builds.log_text(ask, build_id, _int(rest[2], "The log")),
                media_type="text/plain",
            )
    elif rest[1] == "timeline" and method == "GET" and len(rest) <= 3:
        return JSONResponse(
            await builds.timeline(ask, build_id, rest[2] if len(rest) == 3 else None)
        )
    raise j.later(NOT_SERVED)


def render(refused: Refused, request_id: str) -> Response:
    """The error in Azure's shape: a message and a type key, with the challenge on a sign-in
    refusal."""
    headers = {"WWW-Authenticate": 'Basic realm="Azure DevOps"'} if refused.status == 401 else {}
    body = {
        "$id": "1",
        "innerException": None,
        "message": refused.message,
        "typeName": "",
        "typeKey": refused.code,
        "errorCode": 0,
        "eventId": 3000,
    }
    return JSONResponse(body, status_code=refused.status, headers=headers)
