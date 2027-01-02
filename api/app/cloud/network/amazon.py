"""Amazon's network services: API gateways (`apigateway`, REST and HTTP), load balancers
(`elasticloadbalancing`), Route 53 (`route53`) and certificates (`acm`).

The request decides the service: the credential scope of its signature names it, and ACM calls
are told apart by their `CertificateManager.` target. Each service has its own error shape, which
the render reads from the refusal, so a refusal looks the way its service's client expects.
Every service is off until the owner turns it on in settings_amazon.py, and a refusal says so.
"""

import json
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import parse_qs

from starlette.responses import Response

from app.cloud.call import Call, Refused
from app.cloud.network import (
    amazon_cert,
    amazon_dns,
    amazon_http,
    amazon_http_stages,
    amazon_lb,
    amazon_rest,
    amazon_rest_methods,
    amazon_rest_stages,
    proxy,
)
from app.cloud.network.amazon_common import (
    OFF_CERTIFICATES,
    OFF_GATEWAYS,
    Ask,
    net,
    off,
    require,
    signed,
)
from app.cloud.network.amazon_dns_xml import render as render_xml
from app.cloud.network.amazon_rest import json_body

SCOPE = re.compile(r"Credential=[^/,]+/[^/,]+/[^/,]+/([a-z0-9-]+)/aws4_request")
TARGET_PREFIX = "CertificateManager."
INTERNAL = Refused("InternalFailure", "The server failed. Try again.", 500)
STORE = Refused("InvalidParameter", "A value holds a character that cannot be stored.", 400)
CONFLICT = Refused(
    "ConflictException",
    "The change conflicts with another one made at the same time. Try again.",
    409,
)
REST_SERVICES = ("apigateway", "route53", "elasticloadbalancing", "acm")
TOP_REFUSED = {
    "apikeys",
    "usageplans",
    "vpclinks",
    "domainnames",
    "domainnameaccessassociations",
    "rejectdomainnameaccessassociations",
    "clientcertificates",
    "sdktypes",
    "portals",
    "portalproducts",
}
REST_REFUSED = {"documentation", "models", "requestvalidators", "gatewayresponses", "authorizers"}
STAGE_REFUSED = {"cache", "exports", "sdks"}
V2_REFUSED = {"authorizers", "models", "exports", "cors"}
V2_DEEP_REFUSED = {"routeresponses", "requestparameters", "integrationresponses", "cache"}
GATEWAY_SENTENCE = "This part of API Gateway is not served here."
IMPORT_SENTENCE = "Importing an API definition is not served here: make the routes one by one."


def _service(headers: Mapping[str, str]) -> str | None:
    found = SCOPE.search(headers.get("authorization", ""))
    return found.group(1) if found else None


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    if headers.get("x-amz-target", "").startswith(TARGET_PREFIX):
        return True
    if amazon_lb.matches(raw_path, query, headers):
        return True
    return _service(headers) in REST_SERVICES


def _refused_path(path: str, query: str) -> str | None:
    """The reason a gateway path is not served, for the parts this server refuses."""
    parts = path.split("/")
    first = parts[1] if len(parts) > 1 else ""
    if "import" in parse_qs(query).get("mode", []):
        return IMPORT_SENTENCE
    if first in TOP_REFUSED:
        return GATEWAY_SENTENCE
    if first == "restapis" and len(parts) > 3 and parts[3] in REST_REFUSED:
        return GATEWAY_SENTENCE
    if (
        first == "restapis"
        and len(parts) > 5
        and parts[3] == "stages"
        and parts[5] in STAGE_REFUSED
    ):
        return GATEWAY_SENTENCE
    if first == "v2" and len(parts) > 2 and parts[2] in TOP_REFUSED:
        return GATEWAY_SENTENCE
    if first == "v2" and len(parts) > 4 and parts[2] == "apis" and parts[4] in V2_REFUSED:
        return GATEWAY_SENTENCE
    if first == "v2" and len(parts) > 6 and parts[2] == "apis" and parts[6] in V2_DEEP_REFUSED:
        return GATEWAY_SENTENCE
    return None


def _match(
    table: dict[tuple[str, str], Any], method: str, path: str
) -> tuple[Any, dict[str, str]] | None:
    for (verb, template), handler in table.items():
        if verb != method:
            continue
        found = proxy.match_template(template, path)
        if found is not None:
            return handler, found
    return None


def _json(out: object, status: int, request_id: str, kind: str) -> Response:
    text = json.dumps(out) if out is not None else ""
    headers = {"x-amzn-requestid": request_id}
    return Response(text, status, headers=headers, media_type=kind)


async def _gateway(call: Call) -> Response:
    caller = await signed(call, "apigateway")
    require(net().network_gateways_enabled, OFF_GATEWAYS)
    request = call.request
    path = request.raw_path.rstrip("/") or "/"
    sentence = _refused_path(path, request.query)
    if sentence is not None:
        raise off(sentence)
    table = (
        {**amazon_http.HANDLERS, **amazon_http_stages.HANDLERS}
        if path.startswith("/v2/")
        else {**amazon_rest.HANDLERS, **amazon_rest_stages.HANDLERS, **amazon_rest_methods.HANDLERS}
    )
    found = _match(table, request.method, path)
    if found is None:
        raise Refused(
            "NotFoundException", "Invalid API identifier specified: no such operation.", 404
        )
    handler, path_values = found
    query = parse_qs(request.query, keep_blank_values=True)
    ask = Ask(
        call,
        caller,
        params=json_body(request.body),
        path=path_values,
        query={key: values[0] for key, values in query.items()},
        query_all=query,
    )
    status, out = await handler(ask)
    return _json(out, status, request.request_id, "application/json")


async def _acm(call: Call) -> Response:
    caller = await signed(call, "acm")
    require(net().network_certificates_enabled, OFF_CERTIFICATES)
    request = call.request
    operation = request.headers.get("x-amz-target", "")[len(TARGET_PREFIX) :]
    if operation in amazon_cert.REFUSED:
        raise off(amazon_cert.REFUSED[operation])
    handler = amazon_cert.HANDLERS.get(operation)
    if handler is None:
        raise Refused(
            "UnknownOperationException", "This certificate operation does not exist.", 400
        )
    status, out = await handler(Ask(call, caller, params=json_body(request.body)))
    return _json(out, status, request.request_id, "application/x-amz-json-1.1")


def _shape(service: str | None, acm: bool) -> str:
    if acm:
        return "acm"
    return {"apigateway": "rest", "route53": "route53"}.get(service or "", "query")


async def answer(call: Call) -> Response:
    """Answers one call of the four services. A refusal is tagged with the shape of its service,
    so that `render` answers it the way that service's client reads errors."""
    service = _service(call.request.headers)
    acm = call.request.headers.get("x-amz-target", "").startswith(TARGET_PREFIX)
    try:
        if acm:
            return await _acm(call)
        if service == "apigateway":
            return await _gateway(call)
        if service == "route53":
            return await amazon_dns.answer(call)
        return await amazon_lb.answer(call)
    except Refused as refused:
        refused.shape = _shape(service, acm)  # type: ignore[attr-defined]
        raise


def render(refused: Refused, request_id: str) -> Response:
    shape = getattr(refused, "shape", "query")
    if shape == "route53":
        return render_xml(refused, request_id)
    if shape in ("rest", "acm"):
        body = (
            {"message": refused.message}
            if shape == "rest"
            else {"__type": refused.code, "message": refused.message}
        )
        headers = {"x-amzn-errortype": refused.code, "x-amzn-requestid": request_id}
        kind = "application/json" if shape == "rest" else "application/x-amz-json-1.1"
        return Response(json.dumps(body), refused.status, headers=headers, media_type=kind)
    return amazon_lb.render(refused, request_id)


__all__ = ["INTERNAL", "STORE", "answer", "matches", "render"]
