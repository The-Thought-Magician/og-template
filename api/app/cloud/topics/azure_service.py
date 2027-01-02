"""The account calls of Queue Storage: service properties and statistics, the list of queues, and
the user delegation key, which only a bearer caller may ask for.
"""

import xml.etree.ElementTree as ET
from collections.abc import Sequence
from xml.sax.saxutils import escape

from sqlalchemy import select
from starlette.responses import Response

from app.cloud.auth import Caller, public_url
from app.cloud.call import Call, Refused
from app.cloud.topics import azure_delegation, azure_xml
from app.cloud.topics.azure_params import (
    DECLARATION,
    QUEUE_NAME,
    attribute,
    empty,
    number,
    rfc1123,
    xml_response,
)
from app.cloud.topics.storage_auth import KIND
from app.models import CloudFeed, CloudKey

MAX_RESULTS = 5000
PROPERTIES_LIMIT = 64 * 1024


def _metrics(name: str) -> str:
    return (
        f"<{name}><Version>1.0</Version><Enabled>false</Enabled>"
        "<RetentionPolicy><Enabled>false</Enabled></RetentionPolicy></" + name + ">"
    )


DEFAULT_PROPERTIES = (
    "<StorageServiceProperties>"
    "<Logging><Version>1.0</Version><Delete>false</Delete><Read>false</Read><Write>false</Write>"
    "<RetentionPolicy><Enabled>false</Enabled></RetentionPolicy></Logging>"
    + _metrics("HourMetrics")
    + _metrics("MinuteMetrics")
    + "<Cors/></StorageServiceProperties>"
)


async def account(call: Call, caller: Caller, query: dict[str, str]) -> Response:
    """Routes a call on the account: the list of queues, or a `restype=service` call."""
    method, comp = call.request.method, query.get("comp")
    if comp == "list" and method == "GET":
        return await list_queues(call, caller, query)
    if query.get("restype") != "service":
        raise Refused("InvalidUri", "The address names no Queue Storage operation.", 400)
    action = (method, comp)
    if action == ("PUT", "properties"):
        return await set_properties(call, caller)
    if action == ("GET", "properties"):
        return await get_properties(call, caller)
    if action == ("GET", "stats"):
        return statistics(call)
    if action == ("POST", "userdelegationkey"):
        return await azure_delegation.issue(call, caller)
    raise Refused("UnsupportedHttpVerb", "Queue Storage has no such call on the account.", 405)


async def set_properties(call: Call, caller: Caller) -> Response:
    """Keeps the service properties document. Logging, metrics and CORS are not acted on."""
    raw = call.request.body
    if len(raw) > PROPERTIES_LIMIT:
        raise Refused("RequestBodyTooLarge", "The service properties are larger than 64 KB.", 413)
    node = azure_xml.parse(raw, "StorageServiceProperties")
    if node is None:
        raise Refused("MissingRequiredXmlNode", "The service properties are required.", 400)
    key = await _key(call, caller)
    key.settings = {**key.settings, "properties": ET.tostring(node, encoding="unicode")}
    return empty(call, 202)


async def get_properties(call: Call, caller: Caller) -> Response:
    key = await _key(call, caller)
    text = key.settings.get("properties", DEFAULT_PROPERTIES)
    return xml_response(call, 200, f"{DECLARATION}{text}")


async def _key(call: Call, caller: Caller) -> CloudKey:
    # The sign-in has just read this key, so it is there.
    key = await call.session.get(CloudKey, caller.key_id)
    assert key is not None
    return key


def statistics(call: Call) -> Response:
    """This server keeps no geo-replica, so the status is `unavailable`. Not confirmed: what Azure
    answers on a primary endpoint is not in the facts file."""
    body = (
        f"{DECLARATION}<StorageServiceStats><GeoReplication>"
        f"<Status>unavailable</Status><LastSyncTime>{rfc1123(call.now)}</LastSyncTime>"
        "</GeoReplication></StorageServiceStats>"
    )
    return xml_response(call, 200, body)


def _queue_xml(row: CloudFeed, with_metadata: bool) -> str:
    meta = ""
    if with_metadata:
        items: Sequence[Sequence[str]] = row.settings.get("metadata", [])
        meta = "<Metadata>" + "".join(f"<{n}>{escape(v)}</{n}>" for n, v in items) + "</Metadata>"
    return f"<Queue><Name>{escape(row.name)}</Name>{meta}</Queue>"


async def list_queues(call: Call, caller: Caller, query: dict[str, str]) -> Response:
    """The queues the key may see, a page at a time. The marker is the last name of a page."""
    include = query.get("include", "")
    if include not in ("", "metadata"):
        raise Refused("InvalidQueryParameterValue", "The only include value is metadata.", 400)
    size = min(number(query, "maxresults", 1, 10**9, MAX_RESULTS), MAX_RESULTS)
    marker = query.get("marker", "")
    prefix = query.get("prefix", "")
    if marker and not QUEUE_NAME.fullmatch(marker):
        raise Refused("InvalidMarker", "The marker is not one this server gave out.", 400)
    if "\x00" in prefix:
        raise Refused("InvalidQueryParameterValue", "The prefix holds a NUL character.", 400)
    page: list[CloudFeed] = []
    more = False
    if caller.queue_prefix is not None:
        clauses = [
            CloudFeed.cloud == KIND,
            CloudFeed.scope == caller.key_id,
            CloudFeed.name.startswith(prefix, autoescape=True),
            CloudFeed.name.startswith(caller.queue_prefix, autoescape=True),
        ]
        if marker:
            clauses.append(CloudFeed.name > marker)
        found = list(
            await call.session.scalars(
                select(CloudFeed).where(*clauses).order_by(CloudFeed.name).limit(size + 1)
            )
        )
        more = len(found) > size
        page = found[:size]
    next_marker = page[-1].name if more else ""
    endpoint = f"{public_url(call.settings)}/{caller.key_id}/"
    queues = "".join(_queue_xml(row, include == "metadata") for row in page)
    body = (
        f'{DECLARATION}<EnumerationResults ServiceEndpoint="{attribute(endpoint)}">'
        f"<Prefix>{escape(prefix)}</Prefix><Marker>{escape(marker)}</Marker>"
        f"<MaxResults>{size}</MaxResults><Queues>{queues}</Queues>"
        f"<NextMarker>{escape(next_marker)}</NextMarker></EnumerationResults>"
    )
    return xml_response(call, 200, body)
