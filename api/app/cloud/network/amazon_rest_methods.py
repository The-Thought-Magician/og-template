"""API Gateway REST methods, their integrations and responses, and the tags of REST APIs and
stages. The methods live under a resource of a REST API (see amazon_rest.py), and a method's
integration is where the proxy sends its calls.

What the proxy can do is what is served: a MOCK answers with the status in its request template
(200 when none), and an HTTP or HTTP_PROXY integration sends the request to a fixed address that
push.py would accept. Lambda, AWS services, VPC links, caches and velocity templates are refused
here, each with its reason.
"""

import re
from typing import Any
from urllib.parse import unquote

from app.cloud.call import Refused
from app.cloud.network import proxy
from app.cloud.network.amazon_common import Ask, clean_text, off
from app.cloud.network.amazon_rest import (
    Body,
    Handler,
    _bad,
    _head,
    _not_found,
    _patch_list,
    _refuse_fields,
    _tags,
    _without_none,
    load,
)

VERBS = ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "ANY")
INTEGRATION_TYPES = ("MOCK", "HTTP", "HTTP_PROXY")
AUTH_REFUSED = "Only the NONE authorization type is served here: methods need no sign-in."
METHOD_REFUSED = {
    "requestParameters": "Declared request parameters are not checked here, so they are not kept.",
    "requestModels": "Request models are not checked here, so they are not kept.",
    "requestValidatorId": "Request validators are not served here.",
    "authorizerId": AUTH_REFUSED,
    "apiKeyRequired": "API keys are not served here: methods need no key.",
    "authorizationScopes": "Authorization scopes are not served here.",
}
INTEGRATION_REFUSED = {
    "connectionId": "VPC links are not served here: the address must be reachable directly.",
    "credentials": "Credentials for an integration are not served here.",
    "requestParameters": "Parameter mappings are not served here.",
    "contentHandling": "Content handling is not served here.",
    "cacheNamespace": "Caches are not served here.",
    "cacheKeyParameters": "Caches are not served here.",
    "tlsConfig": "Custom TLS settings are not served here.",
    "integrationTarget": "Integration targets are not served here.",
    "responseTransferMode": "Streamed responses are not served here.",
}
TAG_ARN = re.compile(r"arn:aws:apigateway:[a-z0-9-]+::/restapis/([a-z0-9]+)(?:/stages/([^/]+))?")
VTL = "Velocity templates are not served here: a mock reads only the status code."
STATUS_OF = re.compile(r'"statusCode"\s*:\s*(\d{3})')


def _method(doc: dict[str, Any], resource_id: str, verb: str) -> dict[str, Any]:
    resource = doc["resources"].get(resource_id)
    if resource is None:
        raise _not_found("Invalid Resource identifier specified")
    found = resource["methods"].get(verb)
    if found is None:
        raise _not_found("Invalid Method identifier specified")
    return found


def _verb(raw: str) -> str:
    verb = raw.upper()
    if verb not in VERBS:
        raise _bad("The HTTP method is not one this server knows.")
    return verb


def _method_json(method: dict[str, Any]) -> dict[str, Any]:
    body: dict[str, Any] = {
        "httpMethod": method["httpMethod"],
        "authorizationType": "NONE",
        "apiKeyRequired": False,
        "requestParameters": {},
        "requestModels": {},
        "methodResponses": method["methodResponses"],
        "operationName": method.get("operationName"),
    }
    if method.get("integration") is not None:
        body["methodIntegration"] = _integration_json(method["integration"])
    return _without_none(body)


def _integration_json(item: dict[str, Any]) -> dict[str, Any]:
    return _without_none(
        {
            "type": item["type"],
            "httpMethod": item.get("httpMethod"),
            "uri": item.get("uri"),
            "connectionType": "INTERNET",
            "passthroughBehavior": "WHEN_NO_MATCH",
            "requestTemplates": item.get("requestTemplates", {}),
            "timeoutInMillis": 29000,
            "cacheNamespace": None,
            "integrationResponses": item.get("integrationResponses", {}),
        }
    )


def _check_uri(uri: str, local: bool) -> str:
    if "{" in uri or "}" in uri:
        raise off(
            "Path parameters in an integration address are not served here: use a fixed address."
        )
    try:
        proxy.check_target(uri, local)
    except proxy.TargetRefused as refused:
        raise _bad(str(refused)) from None
    return uri


def _check_templates(templates: object) -> dict[str, str]:
    if templates in (None, {}):
        return {}
    if not isinstance(templates, dict) or len(templates) > 20:
        raise _bad("Templates must be a map of at most 20 entries.")
    for text in templates.values():
        if not isinstance(text, str):
            raise _bad("A template must be a string.")
        if "$" in text:
            raise off(VTL)
    return {
        clean_text(k, "content type", 256, low=1): clean_text(v, "template", 65536)
        for k, v in templates.items()
    }


async def put_method(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    verb = _verb(ask.path["http_method"])
    body = ask.params
    _refuse_fields(body, METHOD_REFUSED, METHOD_REFUSED)
    if body.get("authorizationType", "NONE") != "NONE":
        raise off(AUTH_REFUSED)
    resource = doc["resources"].get(ask.path["resource_id"])
    if resource is None:
        raise _not_found("Invalid Resource identifier specified")
    old = resource["methods"].get(verb, {})
    name = body.get("operationName", old.get("operationName"))
    resource["methods"][verb] = {
        "httpMethod": verb,
        "operationName": None if name is None else clean_text(name, "operationName", 256),
        "methodResponses": old.get("methodResponses", {}),
        "integration": old.get("integration"),
    }
    row.doc = doc
    return (200 if old else 201), _method_json(resource["methods"][verb])


async def get_method(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    return 200, _method_json(_method(doc, ask.path["resource_id"], _verb(ask.path["http_method"])))


async def update_method(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    for op in _patch_list(ask.params.get("patchOperations", [])):
        path, value = op["path"], op.get("value")
        if path == "/operationName":
            method["operationName"] = (
                None if op["op"] == "remove" else clean_text(value or "", "operationName", 256)
            )
        elif path == "/authorizationType" and value in (None, "NONE"):
            continue
        elif path == "/authorizationType" or _head(path) in METHOD_REFUSED:
            raise off(AUTH_REFUSED if path == "/authorizationType" else METHOD_REFUSED[_head(path)])
        else:
            raise _bad(f"Unsupported patch path: {path}")
    row.doc = doc
    return 200, _method_json(method)


async def delete_method(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    verb = _verb(ask.path["http_method"])
    _method(doc, ask.path["resource_id"], verb)
    del doc["resources"][ask.path["resource_id"]]["methods"][verb]
    row.doc = doc
    return 204, None


def _integration(method: dict[str, Any]) -> dict[str, Any]:
    if method.get("integration") is None:
        raise _not_found("Invalid Integration identifier specified")
    return method["integration"]


async def put_integration(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    body = ask.params
    _refuse_fields(body, INTEGRATION_REFUSED, INTEGRATION_REFUSED)
    if body.get("connectionType", "INTERNET") != "INTERNET":
        raise off(INTEGRATION_REFUSED["connectionId"])
    kind = body.get("type")
    if kind in ("AWS", "AWS_PROXY"):
        raise off(
            "Lambda and AWS service integrations are not served here: "
            "this server runs no functions."
        )
    if kind not in INTEGRATION_TYPES:
        raise _bad("The integration type must be MOCK, HTTP or HTTP_PROXY.")
    if body.get("passthroughBehavior", "WHEN_NO_MATCH") != "WHEN_NO_MATCH":
        raise off("Only the WHEN_NO_MATCH passthrough behavior is served here.")
    if body.get("timeoutInMillis", 29000) != 29000:
        raise off("Timeouts are not set here: every call waits up to 30 seconds.")
    templates = _check_templates(body.get("requestTemplates"))
    item: dict[str, Any] = {"type": kind, "requestTemplates": {}, "integrationResponses": {}}
    if kind == "MOCK":
        if body.get("uri") is not None:
            raise _bad("A mock integration has no address.")
        item["requestTemplates"] = templates
    else:
        if templates:
            raise off("Request templates are not served for HTTP integrations.")
        if body.get("httpMethod") not in VERBS:
            raise _bad("An HTTP integration needs the HTTP method it sends.")
        item["httpMethod"] = body["httpMethod"]
        item["uri"] = _check_uri(
            clean_text(body.get("uri"), "uri", 2048, low=1), ask.settings.cloud_push_local
        )
    old = method.get("integration")
    if old is not None:
        item["integrationResponses"] = old.get("integrationResponses", {})
    method["integration"] = item
    row.doc = doc
    return (200 if old else 201), _integration_json(item)


async def get_integration(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    return 200, _integration_json(_integration(method))


async def update_integration(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    item = _integration(method)
    for op in _patch_list(ask.params.get("patchOperations", [])):
        path, value = op["path"], op.get("value")
        if path == "/uri" and item["type"] != "MOCK" and op["op"] == "replace":
            item["uri"] = _check_uri(
                clean_text(value, "uri", 2048, low=1), ask.settings.cloud_push_local
            )
        elif path.startswith("/requestTemplates/") and item["type"] == "MOCK":
            key = unquote(path[len("/requestTemplates/") :].replace("~1", "/"))
            if op["op"] == "remove":
                item["requestTemplates"].pop(key, None)
            else:
                item["requestTemplates"].update(_check_templates({key: value or ""}))
        else:
            raise _bad(f"Unsupported patch path: {path}")
    row.doc = doc
    return 200, _integration_json(item)


async def delete_integration(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    _integration(method)
    method["integration"] = None
    row.doc = doc
    return 204, None


def _code(raw: str) -> str:
    code = unquote(raw)
    if not (code.isdigit() and 200 <= int(code) <= 599):
        raise _bad("The status code must be between 200 and 599.")
    return code


async def put_method_response(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    code = _code(ask.path["status_code"])
    body = ask.params
    if body.get("responseParameters") or body.get("responseModels"):
        raise off("Response parameters and models are not checked here, so they are not kept.")
    old = code in method["methodResponses"]
    method["methodResponses"][code] = {"statusCode": code}
    row.doc = doc
    return (200 if old else 201), {"statusCode": code}


async def get_method_response(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    code = _code(ask.path["status_code"])
    if code not in method["methodResponses"]:
        raise _not_found("Invalid Response status code specified")
    return 200, method["methodResponses"][code]


async def delete_method_response(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    code = _code(ask.path["status_code"])
    if code not in method["methodResponses"]:
        raise _not_found("Invalid Response status code specified")
    del method["methodResponses"][code]
    row.doc = doc
    return 204, None


async def put_integration_response(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    method = _method(doc, ask.path["resource_id"], _verb(ask.path["http_method"]))
    item = _integration(method)
    if item["type"] != "MOCK":
        raise off(
            "Integration responses are not served for HTTP integrations: "
            "the backend's own status is passed."
        )
    code = _code(ask.path["status_code"])
    if code not in method["methodResponses"]:
        raise _bad("Add the method response for this status code first.")
    body = ask.params
    if (
        body.get("selectionPattern")
        or body.get("responseParameters")
        or body.get("contentHandling")
    ):
        raise off("Selection patterns, parameters and content handling are not served here.")
    templates = _check_templates(body.get("responseTemplates"))
    old = code in item["integrationResponses"]
    item["integrationResponses"][code] = {"statusCode": code, "responseTemplates": templates}
    row.doc = doc
    return (200 if old else 201), item["integrationResponses"][code]


async def get_integration_response(ask: Ask) -> tuple[int, Body]:
    _, doc = await load(ask, ask.path["restapi_id"])
    item = _integration(_method(doc, ask.path["resource_id"], _verb(ask.path["http_method"])))
    code = _code(ask.path["status_code"])
    if code not in item["integrationResponses"]:
        raise _not_found("Invalid Integration Response status code specified")
    return 200, item["integrationResponses"][code]


async def delete_integration_response(ask: Ask) -> tuple[int, Body]:
    row, doc = await load(ask, ask.path["restapi_id"], lock=True)
    item = _integration(_method(doc, ask.path["resource_id"], _verb(ask.path["http_method"])))
    code = _code(ask.path["status_code"])
    if code not in item["integrationResponses"]:
        raise _not_found("Invalid Integration Response status code specified")
    del item["integrationResponses"][code]
    row.doc = doc
    return 204, None


def _stage_tags(doc: dict[str, Any], stage: str) -> dict[str, Any]:
    found = doc["stages"].get(unquote(stage))
    if found is None:
        raise _not_found("Invalid stage identifier specified")
    return found.setdefault("tags", {})


async def _tag_target(ask: Ask) -> tuple[Any, dict[str, Any], dict[str, str], str | None]:
    """The row, its document, a copy of the tags the resource holds, and the stage if the
    resource is one. Other resources are refused."""
    resource_arn = unquote(ask.path["resource_arn"])
    found = TAG_ARN.fullmatch(resource_arn)
    if found is None:
        raise off("Tags are served for REST APIs and their stages only.")
    row, doc = await load(ask, found.group(1), lock=True)
    stage = found.group(2)
    tags = dict(_stage_tags(doc, stage) if stage else (row.tags or {}))
    return row, doc, tags, stage


def _save_tags(row: Any, doc: dict[str, Any], tags: dict[str, str], stage: str | None) -> None:
    """Writes the tags back: a copy is assigned, so the change is saved with the row."""
    if stage is None:
        row.tags = tags
    else:
        doc["stages"][unquote(stage)]["tags"] = tags
    row.doc = doc


async def get_tags(ask: Ask) -> tuple[int, Body]:
    _, _, tags, _ = await _tag_target(ask)
    return 200, {"tags": tags}


async def put_tags(ask: Ask) -> tuple[int, Body]:
    row, doc, tags, stage = await _tag_target(ask)
    tags.update(_tags(ask.params.get("tags")))
    if len(tags) > 50:
        raise Refused("BadRequestException", "A resource holds at most 50 tags.", 400)
    _save_tags(row, doc, tags, stage)
    return 201, None


async def delete_tags(ask: Ask) -> tuple[int, Body]:
    row, doc, tags, stage = await _tag_target(ask)
    for key in ask.query_all.get("tagKeys", []):
        tags.pop(key, None)
    _save_tags(row, doc, tags, stage)
    return 204, None


HANDLERS: dict[tuple[str, str], Handler] = {
    ("PUT", "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}"): put_method,
    ("GET", "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}"): get_method,
    (
        "PATCH",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}",
    ): update_method,
    (
        "DELETE",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}",
    ): delete_method,
    (
        "PUT",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/integration",
    ): put_integration,
    (
        "GET",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/integration",
    ): get_integration,
    (
        "PATCH",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/integration",
    ): update_integration,
    (
        "DELETE",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/integration",
    ): delete_integration,
    (
        "PUT",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/responses/{status_code}",
    ): put_method_response,
    (
        "GET",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/responses/{status_code}",
    ): get_method_response,
    (
        "DELETE",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/responses/{status_code}",
    ): delete_method_response,
    (
        "PUT",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/integration/responses/{status_code}",
    ): put_integration_response,
    (
        "GET",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/integration/responses/{status_code}",
    ): get_integration_response,
    (
        "DELETE",
        "/restapis/{restapi_id}/resources/{resource_id}/methods/{http_method}/integration/responses/{status_code}",
    ): delete_integration_response,
    ("GET", "/tags/{resource_arn}"): get_tags,
    ("PUT", "/tags/{resource_arn}"): put_tags,
    ("DELETE", "/tags/{resource_arn}"): delete_tags,
}
