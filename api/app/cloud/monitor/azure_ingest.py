"""Azure's Logs Ingestion: one POST of a JSON array of rows to a data collection rule's stream.

The rule's ID names a scope, and this server takes the rule to be the workspace its queries read
(see the docs). A stream's table is its name without `Custom-`, so `Custom-MyTable_CL` is the table
`MyTable_CL`. Each row is one entry: its time is its TimeGenerated, or the time it arrives, and its
fields are the row's columns. The rule's transformation is not run here.
"""

import json
import re
import zlib
from collections.abc import Mapping
from typing import Any

from app.cloud.auth import Caller
from app.cloud.call import Call, Request
from app.cloud.monitor import logs
from app.cloud.monitor.azure_auth import allow
from app.cloud.monitor.azure_common import first
from app.cloud.monitor.azure_time import moment
from app.cloud.monitor.common import Problem, Reply

NAME = "azure"
API_VERSION = "2023-01-01"
# Facts: one call is at most 1 MB, compressed and uncompressed, and one field at most 64 KB.
MAX_CALL = 1024 * 1024
MAX_FIELD = 64 * 1024
# Facts: interactive retention is 30 to 730 days. The default here is the least of them.
RETENTION_DAYS = 30
COLUMN = re.compile(r"[A-Za-z][A-Za-z0-9_]{0,44}")
RESERVED = frozenset(
    {"_ResourceId", "id", "_SubscriptionId", "TenantId", "Type", "UniqueId", "Title"}
)


def _check_version(query: Mapping[str, list[str]]) -> None:
    version = first(query, "api-version")
    if version is None:
        raise Problem("invalid", "The api-version is required.")
    if version != API_VERSION:
        raise Problem("invalid", f"The api-version {version} is not one this server has.")


def _inflate(raw: bytes) -> bytes:
    """The gzip body, read with a limit: a small body that grows past one call is refused, and it
    is not read whole first."""
    inflater = zlib.decompressobj(wbits=16 + zlib.MAX_WBITS)
    try:
        data = inflater.decompress(raw, MAX_CALL + 1)
    except zlib.error:
        raise Problem("invalid", "The gzip body is not valid.") from None
    if inflater.unconsumed_tail or len(data) > MAX_CALL:
        raise Problem("too_large", "The data is larger than one call may be.")
    return data


def _clean(row: dict[str, Any]) -> dict[str, Any]:
    """A row with its column names checked and its long text cut to the field limit."""
    cleaned: dict[str, Any] = {}
    for key, value in row.items():
        if not COLUMN.fullmatch(key) or key in RESERVED:
            raise Problem(
                "invalid",
                "A column name must start with a letter, use letters, digits and _, "
                "be at most 45 long, "
                "and not be a reserved name.",
            )
        if isinstance(value, str) and len(value.encode("utf-8")) > MAX_FIELD:
            value = value.encode("utf-8")[:MAX_FIELD].decode("utf-8", "ignore")
        cleaned[key] = value
    return cleaned


def _rows(request: Request) -> list[dict[str, Any]]:
    """The rows of a call: a JSON array of objects, gzip or not, within the call's size."""
    if not request.headers.get("content-type", "").lower().startswith("application/json"):
        raise Problem("invalid", "The content type must be application/json.")
    if len(request.body) > MAX_CALL:
        raise Problem("too_large", "The data is larger than one call may be.")
    raw = request.body
    if request.headers.get("content-encoding", "").lower() == "gzip":
        raw = _inflate(raw)
    try:
        value = json.loads(raw)
    except ValueError:
        raise Problem("invalid", "The body is not valid JSON.") from None
    if not isinstance(value, list) or not all(isinstance(row, dict) for row in value):
        raise Problem("invalid", "The body must be a JSON array of objects.")
    return [_clean(row) for row in value]


def _at_of(row: dict[str, Any], now: Any) -> Any:
    """The time of a row: its TimeGenerated when it has one, or else the time it arrives."""
    if row.get("TimeGenerated") is None:
        return now
    return moment(row["TimeGenerated"], "TimeGenerated")


async def upload(
    call: Call, caller: Caller, names: Mapping[str, str], query: Mapping[str, list[str]]
) -> Reply:
    """POST /dataCollectionRules/{rule}/streams/{stream}: writes the rows, and answers 204."""
    rule = names["rule"].lower()
    allow(caller, rule)
    _check_version(query)
    table = names["stream"].removeprefix("Custom-")
    if not table:
        raise Problem("invalid", "The stream name is required.")
    rows = _rows(call.request)
    group, _ = await logs.ensure_group(
        call.session,
        NAME,
        rule,
        table,
        settings={"stream": names["stream"]},
        retention_days=RETENTION_DAYS,
    )
    events = [
        logs.Event(at=_at_of(row, call.now), body=json.dumps(row, sort_keys=True), fields=row)
        for row in rows
    ]
    if events:
        await logs.write(
            call.session, group, events, now=call.now, max_event=MAX_CALL, max_batch=MAX_CALL
        )
    return Reply(204)
