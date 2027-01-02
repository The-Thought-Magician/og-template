"""The Table Storage calls: the tables, their ACL, the service properties and the entities.

A call is Table's when its path has the account and one more segment that is `Tables`, `$batch`,
an entity address or a table name, and when it carries the DataServiceVersion header the SDK
sends on every table call. A queue call with the same path shape has no such header, so it stays
with the queue service. A key's name prefix limits the tables it sees: another table is answered
as not found, so its name is not shown.
"""

import json
import re
import xml.etree.ElementTree as ET
from collections.abc import Mapping
from datetime import UTC
from email.utils import format_datetime
from typing import Any
from urllib.parse import parse_qsl, unquote
from xml.sax.saxutils import escape

from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from starlette.responses import Response

from app.cloud.call import Call
from app.cloud.data import azure_auth, azure_batch, azure_filter, azure_sas
from app.cloud.data import azure_codec as codec
from app.cloud.data import azure_entities as entities
from app.cloud.data.azure_errors import table, table_xml
from app.cloud.data.settings_azure import load
from app.cloud.data.tables_azure import AzureEntity, AzureTable
from app.models import CloudKey

NAME = re.compile(r"[A-Za-z][A-Za-z0-9]{2,62}")
SINGLE_TABLE = re.compile(r"Tables\('([^']*)'\)")
QUERY = re.compile(r"(?P<table>[A-Za-z][A-Za-z0-9]{2,62})\(\)")
VERSION = "2019-02-02"
ACL_LIMIT = 5
ACL_PERMISSIONS = frozenset("raud")
XML_BYTES = 64 * 1024
PROPERTIES_KEY = "table_properties"
XML_HEAD = '<?xml version="1.0" encoding="utf-8"?>'
DEFAULT_RULE = "<Enabled>false</Enabled>"
DEFAULT_PROPERTIES = (
    f"{XML_HEAD}<StorageServiceProperties>"
    "<Logging><Version>1.0</Version><Delete>false</Delete><Read>false</Read>"
    f"<Write>false</Write><RetentionPolicy>{DEFAULT_RULE}</RetentionPolicy></Logging>"
    f"<HourMetrics><Version>1.0</Version><Enabled>false</Enabled></HourMetrics>"
    f"<MinuteMetrics><Version>1.0</Version><Enabled>false</Enabled></MinuteMetrics>"
    "<Cors/></StorageServiceProperties>"
)


def names_table(raw_path: str) -> bool:
    """Whether a path is `/account/Tables('name')`. No queue can have that name, and the official
    client deletes a table with no dataserviceversion header."""
    segments = [part for part in raw_path.split("/") if part]
    return len(segments) == 2 and SINGLE_TABLE.fullmatch(unquote(segments[1])) is not None


def matches(raw_path: str, query: str, headers: Mapping[str, str]) -> bool:
    """Whether a call is a Table Storage call, by its path shape and the SDK's version header."""
    segments = [part for part in raw_path.split("/") if part]
    if names_table(raw_path) and "x-ms-version" in headers:
        return True
    if "dataserviceversion" not in headers:
        return False
    if len(segments) == 1:
        return dict(parse_qsl(query)).get("restype") == "service"
    if len(segments) != 2:
        return False
    name = unquote(segments[1])
    return name in ("Tables", "$batch") or "(" in name or bool(NAME.fullmatch(name))


def _json(body: Any, status: int, request_id: str, extra: dict[str, str] | None = None) -> Response:
    headers = {"x-ms-request-id": request_id, "x-ms-version": VERSION} | (extra or {})
    text = json.dumps(body) if body is not None else ""
    media = "application/json;odata=minimalmetadata"
    return Response(text, status, headers=headers, media_type=media if text else None)


def _empty(status: int, request_id: str, extra: dict[str, str] | None = None) -> Response:
    headers = {"x-ms-request-id": request_id, "x-ms-version": VERSION} | (extra or {})
    return Response(status_code=status, headers=headers)


def _xml(body: str, status: int, request_id: str) -> Response:
    headers = {"x-ms-request-id": request_id, "x-ms-version": VERSION}
    return Response(body, status, headers=headers, media_type="application/xml")


def _body(call: Call) -> Any:
    try:
        return json.loads(call.request.body or b"null")
    except ValueError:
        raise table("InvalidInput", "The request body is not JSON.") from None


def _visible(name: str, prefix: str) -> str:
    """The table name, or not found when the key's prefix does not allow it."""
    if not name.startswith(prefix):
        raise table("TableNotFound", "The table specified does not exist.", 404)
    return name


def _allow(
    caller: azure_auth.TableCaller, method: str, name: str, key: tuple[str, str] | None = None
) -> None:
    """Refuses a call a signed link does not cover. A Shared Key or a token covers every call."""
    if caller.grant is not None:
        azure_sas.allows(caller.grant, method, name, key)


def _linked_route(segments: list[str], method: str, params: dict[str, str]) -> bool:
    """The calls a signed link may make: a batch, an entity, a query, and an insert into its table.
    Tables, the table ACL and the service calls are the account's, and a link never reaches them."""
    if len(segments) != 2 or "comp" in params or segments[1] == "Tables":
        return False
    rest = segments[1]
    if rest == "$batch" or azure_batch.KEY.fullmatch(rest) or QUERY.fullmatch(rest):
        return True
    return method == "POST" and NAME.fullmatch(rest) is not None


async def answer(call: Call, caller: azure_auth.TableCaller) -> Response:
    request = call.request
    params = dict(parse_qsl(request.query, keep_blank_values=True))
    segments = [unquote(part) for part in request.raw_path.split("/") if part]
    rid = request.request_id
    if caller.grant is not None and not _linked_route(segments, request.method, params):
        raise table(
            azure_sas.DENIED, "A signed link covers the entities of one table, not this call.", 403
        )
    if len(segments) == 1:
        return await _service(call, caller.account, params)
    rest = segments[1]
    if rest == "$batch":
        return await _batch(call, caller)
    if rest == "Tables":
        return await _tables(call, caller, params)
    single = SINGLE_TABLE.fullmatch(rest)
    if single is not None and request.method == "DELETE":
        await _drop(call, caller, _visible(single.group(1), caller.prefix))
        return _empty(204, rid)
    key = azure_batch.KEY.fullmatch(rest)
    if key is not None:
        return await _entity(call, caller, key["table"], (key["pk"], key["rk"]), params)
    query = QUERY.fullmatch(rest)
    if query is not None:
        return await _query(call, caller, _visible(query.group(1), caller.prefix), params)
    if not NAME.fullmatch(rest):
        raise table("ResourceNotFound", "The specified resource does not exist.", 404)
    name = _visible(rest, caller.prefix)
    if params.get("comp") == "acl":
        return await _acl(call, caller.account, name)
    if request.method != "POST":
        raise table("InvalidInput", "This call needs an entity address.", 400)
    return await _insert(call, caller, name)


async def _service(call: Call, account: str, params: dict[str, str]) -> Response:
    """Table's service properties and statistics. They are kept on the account key."""
    key = await call.session.get(CloudKey, account)
    # The sign-in read this key a moment ago, in the same transaction, so it is there.
    assert key is not None
    rid = call.request.request_id
    if params.get("comp") == "stats":
        when = format_datetime(call.now.astimezone(UTC), usegmt=True)
        stats = (
            f"{XML_HEAD}<StorageServiceStats><GeoReplication><Status>live</Status>"
            f"<LastSyncTime>{when}</LastSyncTime></GeoReplication></StorageServiceStats>"
        )
        return _xml(stats, 200, rid)
    if params.get("comp") != "properties":
        raise table_xml("InvalidQueryParameterValue", "Only comp=properties or comp=stats.")
    if call.request.method == "GET":
        stored = (key.settings or {}).get(PROPERTIES_KEY)
        return _xml(stored if isinstance(stored, str) else DEFAULT_PROPERTIES, 200, rid)
    if call.request.method != "PUT":
        raise table_xml("UnsupportedHttpVerb", "Only GET and PUT are allowed here.", 405)
    text = call.request.body.decode("utf-8", "replace")
    if len(call.request.body) > XML_BYTES or "<!DOCTYPE" in text:
        raise table_xml("InvalidXmlDocument", "The properties are too large or hold a DOCTYPE.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise table_xml("InvalidXmlDocument", "The properties are not well-formed XML.") from None
    if root.tag != "StorageServiceProperties":
        raise table_xml("InvalidXmlDocument", "The root element must be StorageServiceProperties.")
    key.settings = {**(key.settings or {}), PROPERTIES_KEY: text}
    return _empty(202, rid)


async def _tables(call: Call, caller: azure_auth.TableCaller, params: dict[str, str]) -> Response:
    rid = call.request.request_id
    session = call.session
    if call.request.method == "GET":
        top = entities.page_limit(_int(params.get("$top")))
        # The key's prefix and the page start are part of the query, so one page is read, not all.
        statement = _table_select(caller.account).where(
            AzureTable.name.startswith(caller.prefix, autoescape=True)
        )
        start = params.get("NextTableName")
        if start is not None:
            statement = statement.where(AzureTable.name > start)
        found = (await session.scalars(statement.limit(top + 1))).all()
        page, more = [row.name for row in found[:top]], len(found) > top
        wire = [
            {
                "odata.type": f"{caller.account}.Tables",
                "odata.id": f"https://{caller.account}.table.core.windows.net/Tables('{name}')",
                "odata.editLink": f"Tables('{name}')",
                "TableName": name,
            }
            for name in page
        ]
        extra = {"x-ms-continuation-NextTableName": page[-1]} if more and page else {}
        return _json({"odata.metadata": "", "value": wire}, 200, rid, extra)
    if call.request.method != "POST":
        raise table("InvalidInput", "Tables accepts GET to list and POST to create.", 405)
    body = _body(call)
    name = body.get("TableName") if isinstance(body, dict) else None
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise table(
            "InvalidInput", "A table name is 3 to 63 letters and digits, starting with a letter."
        )
    if not name.startswith(caller.prefix):
        raise table("AuthorizationFailure", "This key may not make a table with that name.", 403)
    try:
        async with session.begin_nested():
            session.add(AzureTable(account=caller.account, name=name, acl=[]))
            await session.flush()
    except IntegrityError:
        raise table("TableAlreadyExists", "The table specified already exists.", 409) from None
    if call.request.headers.get("prefer") == "return-no-content":
        return _empty(204, rid)
    return _json({"odata.metadata": "", "TableName": name}, 201, rid)


def _table_select(account: str) -> Any:
    return select(AzureTable).where(AzureTable.account == account).order_by(AzureTable.name)


def _int(text: str | None) -> int | None:
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        raise table("InvalidInput", "$top is not a whole number.") from None


async def _drop(call: Call, caller: azure_auth.TableCaller, name: str) -> None:
    row = await entities.table_row(call.session, caller.account, name)
    await call.session.execute(
        delete(AzureEntity).where(
            AzureEntity.account == caller.account, AzureEntity.table_name == name
        )
    )
    await call.session.delete(row)
    await call.session.flush()


async def _insert(call: Call, caller: azure_auth.TableCaller, name: str) -> Response:
    rid = call.request.request_id
    body = _body(call)
    if isinstance(body, dict):
        _allow(
            caller, "POST", name, (str(body.get("PartitionKey", "")), str(body.get("RowKey", "")))
        )
    else:
        _allow(caller, "POST", name)
    row, wire = await entities.insert(call.session, caller.account, name, body, call.now)
    headers = {"ETag": codec.etag_of(row.stamp)}
    if call.request.headers.get("prefer") == "return-no-content":
        return _empty(204, rid, headers)
    return _json(wire, 201, rid, headers)


async def _entity(
    call: Call,
    caller: azure_auth.TableCaller,
    table_name: str,
    key: tuple[str, str],
    params: dict[str, str],
) -> Response:
    request = call.request
    rid = request.request_id
    name = _visible(table_name, caller.prefix)
    method = request.method
    _allow(caller, method, name, key)
    if_match = request.headers.get("if-match")
    if method == "GET":
        row = await entities.get(call.session, caller.account, name, key)
        return _json(
            entities.shape(row, _select(params)), 200, rid, {"ETag": codec.etag_of(row.stamp)}
        )
    if method in ("PUT", "PATCH", "MERGE"):
        row = await entities.write(
            call.session,
            caller.account,
            name,
            key,
            _body(call),
            call.now,
            merge=method != "PUT",
            if_match=if_match,
            upsert=if_match is None,
        )
        return _empty(204, rid, {"ETag": codec.etag_of(row.stamp)})
    if method == "DELETE":
        if if_match is None:
            raise table("InvalidInput", "An If-Match header is needed to delete an entity.")
        await entities.delete(call.session, caller.account, name, key, if_match)
        return _empty(204, rid)
    raise table("InvalidInput", "This method is not allowed on an entity.", 405)


def _select(params: dict[str, str]) -> list[str] | None:
    if "$select" not in params:
        return None
    return [name.strip() for name in params["$select"].split(",") if name.strip()]


async def _query(
    call: Call, caller: azure_auth.TableCaller, name: str, params: dict[str, str]
) -> Response:
    if call.request.method != "GET":
        raise table("InvalidInput", "A query is a GET.", 405)
    _allow(caller, "GET", name)
    settings = load()
    node = azure_filter.parse(params["$filter"]) if "$filter" in params else None
    top = entities.page_limit(_int(params.get("$top")))
    start = None
    if "NextPartitionKey" in params or "NextRowKey" in params:
        start = (params.get("NextPartitionKey", ""), params.get("NextRowKey", ""))
    page = await entities.query(
        call.session,
        caller.account,
        name,
        node,
        top=top,
        start=start,
        budget=settings.azure_data_scan_rows,
        seconds=settings.azure_data_query_seconds,
    )
    body = {
        "odata.metadata": f"/{caller.account}/$metadata#{name}",
        "value": [
            entities.shape(row, _select(params))
            for row in page.rows
            if caller.grant is None or caller.grant.covers((row.partition_key, row.row_key))
        ],
    }
    extra: dict[str, str] = {}
    if page.next_key is not None:
        extra = {
            "x-ms-continuation-NextPartitionKey": page.next_key[0],
            "x-ms-continuation-NextRowKey": page.next_key[1],
        }
    return _json(body, 200, call.request.request_id, extra)


async def _acl(call: Call, account: str, name: str) -> Response:
    row = await entities.table_row(call.session, account, name)
    rid = call.request.request_id
    if call.request.method == "GET":
        return _xml(_signed_identifiers(row.acl), 200, rid)
    if call.request.method != "PUT":
        raise table_xml("UnsupportedHttpVerb", "Only GET and PUT are allowed here.", 405)
    if len(call.request.body) > XML_BYTES:
        raise table_xml("RequestBodyTooLarge", "The ACL is too large.", 413)
    row.acl = _read_identifiers(call.request.body.decode("utf-8", "replace"))
    await call.session.flush()
    return _empty(204, rid)


def _signed_identifiers(acl: list[dict[str, str]]) -> str:
    # The stored texts came from a client, so each is escaped before it is written into XML.
    parts = []
    for policy in acl:
        parts.append(
            f"<SignedIdentifier><Id>{escape(policy['id'])}</Id><AccessPolicy>"
            f"<Start>{escape(policy['start'])}</Start><Expiry>{escape(policy['expiry'])}</Expiry>"
            f"<Permission>{escape(policy['permission'])}</Permission></AccessPolicy></SignedIdentifier>"
        )
    return f"{XML_HEAD}<SignedIdentifiers>{''.join(parts)}</SignedIdentifiers>"


def _read_identifiers(text: str) -> list[dict[str, str]]:
    if "<!DOCTYPE" in text:
        raise table_xml("InvalidXmlDocument", "The ACL holds a DOCTYPE, which is not accepted.")
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise table_xml("InvalidXmlDocument", "The ACL is not well-formed XML.") from None
    found = root.findall("SignedIdentifier")
    if len(found) > ACL_LIMIT:
        raise table_xml("InvalidXmlDocument", "A table holds at most five stored access policies.")
    out = []
    for item in found:
        policy = item.find("AccessPolicy")
        if policy is None or item.findtext("Id") is None:
            raise table_xml(
                "InvalidXmlDocument", "An access policy needs an Id and an AccessPolicy."
            )
        permission = (policy.findtext("Permission") or "").strip()
        if not permission or set(permission) - ACL_PERMISSIONS:
            raise table_xml("InvalidXmlDocument", "A permission letter is not r, a, u or d.")
        out.append(
            {
                "id": item.findtext("Id") or "",
                "start": policy.findtext("Start") or "",
                "expiry": policy.findtext("Expiry") or "",
                "permission": permission,
            }
        )
    return out


def _check_batch(
    changes: list[tuple[str, str, dict[str, str], str]], caller: azure_auth.TableCaller
) -> None:
    """Every change of a batch must be in the key's tables, and inside a signed link's grant.
    An insert is checked by the keys in its body, the keys it writes."""
    for verb, name, key, _headers, _content in azure_batch.planned(changes):
        _visible(name, caller.prefix)
        _allow(caller, verb, name, key)


async def _batch(call: Call, caller: azure_auth.TableCaller) -> Response:
    changes = azure_batch.parse(
        call.request.body, call.request.headers.get("content-type", ""), caller.account
    )
    _check_batch(changes, caller)
    replies = await azure_batch.run(call.session, caller.account, changes, call.now)
    body, media = azure_batch.answer(replies)
    return Response(
        body, 202, headers={"x-ms-request-id": call.request.request_id}, media_type=media
    )
