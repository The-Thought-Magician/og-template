"""PutLogs: a batch of log entries written to one of our logs.

Each batch names a source, a type and a subject, and its entries carry their own data and time,
or the batch's default time. The data of an entry is cut to MAX_DATA characters, as Oracle
truncates it rather than refusing it. The batch's source, type and subject are kept with each
entry, so a search can read them as fields.
"""

import uuid
from collections.abc import Mapping
from typing import Any

from app.cloud.monitor import logs
from app.cloud.monitor.common import Problem, Reply
from app.cloud.monitor.oracle_base import log_row, moment
from app.cloud.topics.oracle_shape import Req

MAX_DATA = 10_000
MAX_ENTRY = 1024 * 1024
# The body limit of one call: not in the facts file, so this is the call's own limit.
MAX_BATCH = 8 * 1024 * 1024


def _text(raw: Mapping[str, Any], name: str, *, required: bool = False) -> str | None:
    value = raw.get(name)
    if value is None:
        if required:
            raise Problem("invalid", f"{name} is required.")
        return None
    if not isinstance(value, str):
        raise Problem("invalid", f"{name} must be a string.")
    return value


def _entry(raw: object, source: str, kind: str, subject: str | None, default_at: Any) -> logs.Event:
    if not isinstance(raw, dict):
        raise Problem("invalid", "Each entry must be a JSON object.")
    data = _text(raw, "data", required=True) or ""
    try:
        entry_id = str(uuid.UUID(_text(raw, "id", required=True) or ""))
    except ValueError:
        raise Problem("invalid", "An entry id must be a UUID.") from None
    at = moment(raw["time"], "time") if raw.get("time") is not None else default_at
    fields: dict[str, Any] = {"source": source, "type": kind, "specversion": "1.0"}
    if subject is not None:
        fields["subject"] = subject
    return logs.Event(at=at, body=data[:MAX_DATA], fields=fields, insert_id=entry_id)


def _batch(raw: object) -> list[logs.Event]:
    if not isinstance(raw, dict):
        raise Problem("invalid", "Each log entry batch must be a JSON object.")
    entries = raw.get("entries")
    if not isinstance(entries, list) or not entries:
        raise Problem("invalid", "A batch needs at least one entry.")
    source = _text(raw, "source", required=True) or ""
    kind = _text(raw, "type", required=True) or ""
    subject = _text(raw, "subject")
    default_at = moment(raw.get("defaultlogentrytime"), "defaultlogentrytime")
    return [_entry(item, source, kind, subject, default_at) for item in entries]


async def put_logs(req: Req) -> Reply:
    """Writes every entry of every batch, in one transaction. A disabled log takes no entries."""
    body: Mapping[str, Any] = req.body
    if body.get("specversion") != "1.0":
        raise Problem("invalid", 'specversion must be "1.0".')
    batches = body.get("logEntryBatches")
    if not isinstance(batches, list) or not batches:
        raise Problem("invalid", "logEntryBatches needs at least one batch.")
    row = await log_row(req.session, req.scope, req.args["logId"])
    if row is None:
        raise Problem("missing", "The log does not exist, or you cannot use it.")
    if not req.caller.may_use_monitor(str(row.settings.get("displayName", ""))):
        raise Problem("denied", "The key may not write to this log.")
    if not row.settings.get("isEnabled", True):
        raise Problem("invalid", "The log is not enabled, so it takes no entries.")
    events: list[logs.Event] = []
    for batch in batches:
        events.extend(_batch(batch))
    await logs.write(
        req.session, row, events, now=req.now, max_event=MAX_ENTRY, max_batch=MAX_BATCH
    )
    return Reply(200)
