"""Amazon Lambda: functions, in Lambda's own REST paths (rest-json), signed with Signature Version 4
for `lambda`.

A call is one of Lambda's if its path starts with a Lambda version date and its signature names the
`lambda` service. The routes are listed here; the calls are in amazon_functions_crud.py, _aliases.py
and _invoke.py, the layers in
amazon_layers.py, the event source mappings in amazon_event_mappings.py and the addresses in
amazon_function_urls.py.
The calls this machine does not serve are in amazon_functions_refused.py.
Build pipelines (CodeBuild) are the other part, in amazon_functions_builds.py.
"""

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from urllib.parse import parse_qs, unquote

from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import amazon_async_config as async_config
from app.cloud.compute import amazon_event_mappings as mappings
from app.cloud.compute import amazon_function_urls as function_urls
from app.cloud.compute import amazon_functions_aliases as aliases
from app.cloud.compute import amazon_functions_crud as crud
from app.cloud.compute import amazon_functions_invoke as invoke_calls
from app.cloud.compute import amazon_functions_refused as refused_calls
from app.cloud.compute import amazon_layers as layers
from app.cloud.compute import amazon_stream as stream
from app.cloud.compute.amazon_functions_common import Ask, Reply, compute_settings, json_object
from app.cloud.containers import ContainerError, ContainerRefused

SCOPE = re.compile(r"Credential=[^/,]+/[^/,]+/[^/,]+/lambda/aws4_request")
VERSION_PATH = re.compile(r"/20\d\d-\d\d-\d\d/")
OFF = (
    "Functions are off on this machine: set FUNCTIONS_ENABLED=true and "
    "CLOUD_RUN_CONTAINERS=true to use them."
)
INTERNAL = Refused("ServiceException", "The Lambda service failed. Try again.", 500)
STORE = Refused(
    "InvalidParameterValueException", "A value holds a character that cannot be stored.", 400
)
UNKNOWN = Refused("ResourceNotFoundException", "This call does not exist in Lambda's API.", 404)
Handler = Callable[[Ask], Awaitable[Reply]]

F = r"(?P<FunctionName>[^/]+)"
N = r"(?P<Name>[^/]+)"
R = r"(?P<Resource>[^/]+)"
L = r"(?P<LayerName>[^/]+)"
V = r"(?P<VersionNumber>[^/]+)"
U = r"(?P<UUID>[^/]+)"
# The routes, as Lambda's model gives them: (method, path pattern, the call).
ROUTES: tuple[tuple[str, re.Pattern[str], Handler], ...] = tuple(
    (method, re.compile(pattern), handler)
    for method, pattern, handler in (
        ("POST", r"/2015-03-31/functions", crud.create_function),
        ("GET", r"/2015-03-31/functions", crud.list_functions),
        ("GET", rf"/2015-03-31/functions/{F}", crud.get_function),
        ("DELETE", rf"/2015-03-31/functions/{F}", crud.delete_function),
        ("GET", rf"/2015-03-31/functions/{F}/configuration", crud.get_configuration),
        ("PUT", rf"/2015-03-31/functions/{F}/configuration", crud.update_configuration),
        ("PUT", rf"/2015-03-31/functions/{F}/code", crud.update_code),
        ("POST", rf"/2015-03-31/functions/{F}/versions", crud.publish_version),
        ("GET", rf"/2015-03-31/functions/{F}/versions", crud.list_versions),
        ("POST", rf"/2015-03-31/functions/{F}/aliases", aliases.create_alias),
        ("GET", rf"/2015-03-31/functions/{F}/aliases", aliases.list_aliases),
        ("GET", rf"/2015-03-31/functions/{F}/aliases/{N}", aliases.get_alias),
        ("PUT", rf"/2015-03-31/functions/{F}/aliases/{N}", aliases.update_alias),
        ("DELETE", rf"/2015-03-31/functions/{F}/aliases/{N}", aliases.delete_alias),
        ("GET", r"/2018-10-31/layers", layers.list_or_find),
        ("GET", rf"/2018-10-31/layers/{L}/versions", layers.list_layer_versions),
        ("POST", rf"/2018-10-31/layers/{L}/versions", layers.publish_layer_version),
        ("GET", rf"/2018-10-31/layers/{L}/versions/{V}", layers.get_layer_version),
        ("DELETE", rf"/2018-10-31/layers/{L}/versions/{V}", layers.delete_layer_version),
        ("POST", r"/2015-03-31/event-source-mappings", mappings.create_mapping),
        ("GET", r"/2015-03-31/event-source-mappings", mappings.list_mappings),
        ("GET", rf"/2015-03-31/event-source-mappings/{U}", mappings.get_mapping),
        ("PUT", rf"/2015-03-31/event-source-mappings/{U}", mappings.update_mapping),
        ("DELETE", rf"/2015-03-31/event-source-mappings/{U}", mappings.delete_mapping),
        ("POST", rf"/2021-10-31/functions/{F}/url", function_urls.create_url),
        ("GET", rf"/2021-10-31/functions/{F}/url", function_urls.get_url),
        ("PUT", rf"/2021-10-31/functions/{F}/url", function_urls.update_url),
        ("DELETE", rf"/2021-10-31/functions/{F}/url", function_urls.delete_url),
        ("GET", rf"/2021-10-31/functions/{F}/urls", function_urls.list_urls),
        ("POST", rf"/2015-03-31/functions/{F}/invocations", invoke_calls.invoke),
        ("GET", rf"/2019-09-25/functions/{F}/event-invoke-config", async_config.get_config),
        ("PUT", rf"/2019-09-25/functions/{F}/event-invoke-config", async_config.put_config),
        ("POST", rf"/2019-09-25/functions/{F}/event-invoke-config", async_config.update_config),
        ("DELETE", rf"/2019-09-25/functions/{F}/event-invoke-config", async_config.delete_config),
        ("GET", rf"/2019-09-25/functions/{F}/event-invoke-config/list", async_config.list_configs),
        (
            "POST",
            rf"/2021-11-15/functions/{F}/response-streaming-invocations",
            stream.invoke_stream,
        ),
        ("POST", rf"/2014-11-13/functions/{F}/invoke-async", invoke_calls.invoke_async),
        ("POST", rf"/2017-03-31/tags/{R}", aliases.tag_resource),
        ("GET", rf"/2017-03-31/tags/{R}", aliases.list_tags),
        ("DELETE", rf"/2017-03-31/tags/{R}", aliases.untag_resource),
        ("PUT", rf"/2017-10-31/functions/{F}/concurrency", aliases.put_concurrency),
        ("GET", rf"/2019-09-30/functions/{F}/concurrency", aliases.get_concurrency),
        ("DELETE", rf"/2017-10-31/functions/{F}/concurrency", aliases.delete_concurrency),
        ("GET", r"/2016-08-19/account-settings", aliases.account_settings),
    )
)
# The calls whose body is the payload itself, not JSON.
RAW_BODY = (invoke_calls.invoke, invoke_calls.invoke_async, stream.invoke_stream)


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether the request is a Lambda call: a Lambda version date in the path, and a `lambda`
    signature."""
    if VERSION_PATH.match(raw_path) is None:
        return False
    return SCOPE.search(headers.get("authorization", "")) is not None


def _route(method: str, path: str) -> tuple[Handler, dict[str, str]] | None:
    for route_method, pattern, handler in ROUTES:
        if route_method != method:
            continue
        found = pattern.fullmatch(path)
        if found is not None:
            return handler, {
                key: unquote(value) for key, value in found.groupdict().items() if value is not None
            }
    return None


def _query(text: str) -> tuple[dict[str, str], dict[str, list[str]]]:
    """The first value of each query name, and every value of each (a list such as TagKeys)."""
    lists = parse_qs(text, keep_blank_values=True)
    return {key: values[0] for key, values in lists.items()}, lists


async def answer(call: Call) -> Response:
    request = call.request
    caller = await auth.amazon_caller(call, "lambda")
    if not compute_settings().functions_enabled:
        raise Refused("InvalidParameterValueException", OFF, 400)
    refused = refused_calls.refusal(request.method, request.raw_path)
    if refused is not None:
        raise refused
    routed = _route(request.method, request.raw_path)
    if routed is None:
        raise UNKNOWN
    handler, path = routed
    query, lists = _query(request.query)
    ask = Ask(
        call=call,
        caller=caller,
        path=path,
        query=query,
        params={} if handler in RAW_BODY else json_object(request.body),
        headers=request.headers,
        body=request.body,
        lists=lists,
    )
    try:
        reply = await handler(ask)
    except ContainerRefused as error:
        raise Refused("InvalidParameterValueException", error.message, 400) from None
    except ContainerError as error:
        raise Refused("ServiceException", error.message, 500) from None
    headers = {"x-amzn-requestid": request.request_id} | reply.headers
    if reply.raw is not None:
        return Response(reply.raw, reply.status, headers=headers, media_type="application/json")
    if reply.body is not None:
        return Response(
            json.dumps(reply.body), reply.status, headers=headers, media_type="application/json"
        )
    return Response(b"", reply.status, headers=headers)


def render(refused: Refused, request_id: str) -> Response:
    """Lambda's error shape: the code in the x-amzn-errortype header, and the message in the
    body."""
    body = {"Type": "User" if refused.status < 500 else "Service", "message": refused.message}
    headers = {"x-amzn-errortype": refused.code, "x-amzn-requestid": request_id}
    return Response(
        json.dumps(body), refused.status, headers=headers, media_type="application/json"
    )
