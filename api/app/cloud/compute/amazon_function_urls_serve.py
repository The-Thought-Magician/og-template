"""The public address of a function: a request to /lambda-url/<id>/ calls the function and answers
with what it returns.

The request becomes Lambda's payload format 2.0 event. A function's answer is a proxy answer when it
is an object with
a statusCode; any other answer is the body, as JSON. An AuthType of AWS_IAM needs a signed request
from a key that may
use the function. CORS rules are applied to each answer, and an OPTIONS preflight is answered here.
"""

from __future__ import annotations

import base64
import json
import random
from typing import Any
from urllib.parse import parse_qs

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import amazon_functions_store as store
from app.cloud.compute.amazon_functions_common import check_key, compute_settings, too_large
from app.cloud.compute.amazon_functions_invoke import pick_version, target_for
from app.cloud.compute.amazon_functions_run import get_runtime
from app.cloud.compute.tables_amazon_lambda import CloudFunctionUrl

PREFIX = "/lambda-url/"
MAX_PAYLOAD = 6 * 1024 * 1024
OFF = (
    "Functions are off on this machine: set FUNCTIONS_ENABLED=true and "
    "CLOUD_RUN_CONTAINERS=true to use them."
)
INTERNAL = Refused("ServiceException", "The Lambda service failed. Try again.", 500)
STORE = Refused(
    "InvalidParameterValueException", "A value holds a character that cannot be stored.", 400
)
INTERNAL_BODY = b'{"Message": "Internal Server Error"}'
MISSING = Refused("ResourceNotFoundException", "The function URL does not exist.", 404)
_rng = random.Random()


def matches(raw_path: str, query: str, headers: Any) -> bool:
    """A function URL is any call under /lambda-url/. It carries no Lambda scope, so it is told
    apart by its path."""
    return raw_path.startswith(PREFIX)


def _split(raw_path: str) -> tuple[str, str]:
    """The URL ID and the path the function sees. An empty path is the root, as a function URL gives
    it."""
    url_id, _, tail = raw_path[len(PREFIX) :].partition("/")
    return url_id, "/" + tail


def _lower(headers: Any) -> dict[str, str]:
    return {str(key).lower(): str(value) for key, value in headers.items()}


def _body_of(raw: bytes) -> tuple[str, bool]:
    """The body as text, or as base64 when it is not text: the flag says which, as Lambda's event
    does."""
    if not raw:
        return "", False
    try:
        return raw.decode("utf-8"), False
    except UnicodeDecodeError:
        return base64.b64encode(raw).decode("ascii"), True


def event_of(call: Call, url_id: str, path: str, host: str) -> bytes:
    """Lambda's payload format 2.0 for a function URL: the path, query, headers, body and request
    context."""
    request = call.request
    headers = _lower(request.headers)
    text, encoded = _body_of(request.body)
    query = {
        key: ",".join(values)
        for key, values in parse_qs(request.query, keep_blank_values=True).items()
    }
    event: dict[str, Any] = {
        "version": "2.0",
        "routeKey": "$default",
        "rawPath": path,
        "rawQueryString": request.query,
        "headers": headers,
        "requestContext": {
            "accountId": "anonymous",
            "apiId": url_id,
            "domainName": host,
            "domainPrefix": url_id,
            "http": {
                "method": request.method,
                "path": path,
                "protocol": "HTTP/1.1",
                "sourceIp": "127.0.0.1",
                "userAgent": headers.get("user-agent", ""),
            },
            "requestId": request.request_id,
            "routeKey": "$default",
            "stage": "$default",
            "time": call.now.strftime("%d/%b/%Y:%H:%M:%S +0000"),
            "timeEpoch": int(call.now.timestamp() * 1000),
        },
        "isBase64Encoded": encoded,
    }
    if query:
        event["queryStringParameters"] = query
    if text:
        event["body"] = text
    return json.dumps(event).encode("utf-8")


def cors_headers(cors: dict[str, Any], origin: str | None) -> dict[str, str]:
    """The CORS headers an answer carries, from the address's rules. An origin that is not allowed
    gets none."""
    origins = cors.get("AllowOrigins") or []
    if not cors or not origins:
        return {}
    if "*" in origins:
        allowed = "*"
    elif origin is not None and origin in origins:
        allowed = origin
    else:
        return {}
    out = {"Access-Control-Allow-Origin": allowed}
    if cors.get("AllowCredentials"):
        out["Access-Control-Allow-Credentials"] = "true"
    if cors.get("AllowMethods"):
        out["Access-Control-Allow-Methods"] = ",".join(cors["AllowMethods"])
    if cors.get("AllowHeaders"):
        out["Access-Control-Allow-Headers"] = ",".join(cors["AllowHeaders"])
    if cors.get("ExposeHeaders"):
        out["Access-Control-Expose-Headers"] = ",".join(cors["ExposeHeaders"])
    if "MaxAge" in cors:
        out["Access-Control-Max-Age"] = str(cors["MaxAge"])
    return out


def failed_answer(extra: dict[str, str]) -> Response:
    """A function that failed answers a plain 502. Its error text can hold a stack trace, so it is
    not shown to the caller."""
    return Response(INTERNAL_BODY, 502, headers=extra | {"content-type": "application/json"})


def answer_of(payload: bytes, extra: dict[str, str]) -> Response:
    """The function's answer as a response. A proxy answer sets the status, headers and body; any
    other is the body."""
    try:
        value = json.loads(payload)
    except ValueError:
        return Response(payload, 200, headers=extra | {"content-type": "text/plain; charset=utf-8"})
    if isinstance(value, dict) and "statusCode" in value:
        status = value.get("statusCode")
        if not isinstance(status, int) or not 100 <= status <= 599:
            return Response(
                INTERNAL_BODY, 502, headers=extra | {"content-type": "application/json"}
            )
        headers = {str(k): str(v) for k, v in (value.get("headers") or {}).items()}
        body = value.get("body", "")
        try:
            raw = (
                base64.b64decode(body)
                if value.get("isBase64Encoded")
                else str(body).encode("utf-8")
            )
        except (ValueError, TypeError):
            return Response(
                INTERNAL_BODY, 502, headers=extra | {"content-type": "application/json"}
            )
        return Response(raw, status, headers=extra | headers)
    return Response(payload, 200, headers=extra | {"content-type": "application/json"})


async def _row(session: AsyncSession, url_id: str) -> CloudFunctionUrl:
    row = await session.scalar(select(CloudFunctionUrl).where(CloudFunctionUrl.url_id == url_id))
    if row is None:
        raise MISSING
    return row


async def _view(
    session: AsyncSession, settings: Any, region: str, row: CloudFunctionUrl
) -> tuple[store.View, Any]:
    """The view a call runs: the qualifier's version, or a weighted share of an alias's second
    version."""
    fn = await store.need(session, settings, region, row.function_name)
    qualifier = row.qualifier or None
    if qualifier and not qualifier.isdigit() and qualifier != "$LATEST":
        alias = await store.get_alias(session, fn, qualifier)
        if alias is not None and alias.routing:
            qualifier = pick_version(alias, _rng)
    view = await store.view_of(session, settings, region, fn, qualifier)
    return view, fn


async def answer(call: Call) -> Response:
    """One call to an address: a preflight, an AWS_IAM check, the function, and the answer with its
    CORS headers."""
    request = call.request
    region = call.settings.cloud_region
    session = call.session
    url_id, path = _split(request.raw_path)
    row = await _row(session, url_id)
    headers = _lower(request.headers)
    origin = headers.get("origin")
    cors = dict(row.cors or {})
    if request.method == "OPTIONS" and "access-control-request-method" in headers and cors:
        return Response(b"", 204, headers=cors_headers(cors, origin))
    settings = compute_settings()
    if not settings.functions_enabled:
        raise Refused("ServiceException", OFF, 503)
    if row.auth_type == "AWS_IAM":
        caller = await auth.amazon_caller(call, "lambda")
        check_key(caller, row.function_name)
    if len(request.body) > MAX_PAYLOAD:
        raise too_large("The payload is larger than 6 MB.")
    view, fn = await _view(session, settings, region, row)
    target = await target_for(session, row.function_name, view, region, fn.reserved)
    event = event_of(call, url_id, path, headers.get("host", "127.0.0.1"))
    outcome = await get_runtime().invoke(target, event, int(view.config["timeout_s"]))
    extra = cors_headers(cors, origin)
    if outcome.function_error:
        return failed_answer(extra)
    return answer_of(outcome.payload, extra)


def render(refused: Refused, request_id: str) -> Response:
    """The error of an address: the code in the x-amzn-errortype header, and the message in the
    body."""
    body = {"Message": refused.message}
    headers = {"x-amzn-errortype": refused.code, "x-amzn-requestid": request_id}
    return Response(
        json.dumps(body), refused.status, headers=headers, media_type="application/json"
    )
