"""Exports and imports of tables as files in our own folder, in DynamoDB JSON.

DynamoDB writes these files to Amazon S3, and this server has no S3. Here an S3Bucket is a folder
under DYNAMO_EXPORT_DIR, laid out as DynamoDB lays out its own: AWSDynamoDB/<export id>/data holds
gzip files with one {"Item": ...} JSON object per line, and manifest-summary.json says what they
hold. A call runs inside one transaction, and each export or import is over at once: it is
COMPLETED or FAILED, never IN_PROGRESS. Exports of a point in time use the point-in-time history.
"""

import gzip
import itertools
import json
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from app.cloud.call import Refused
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_tables as tables
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_backup import _state_at
from app.cloud.data.amazon_common import (
    Ask,
    Body,
    epoch_time,
    int_param,
    may_use,
    object_param,
    table_arn,
    table_name_from,
    table_named,
    text_param,
)
from app.cloud.data.amazon_store import Store, indexes_of
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoExport, DynamoImport, DynamoItem

BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
SEGMENT = re.compile(r"[A-Za-z0-9_.-]{1,255}")
EXPORT_ARN = re.compile(
    r"arn:aws:dynamodb:[^:]+:[^:]+:table/([a-zA-Z0-9_.-]+)/export/[-0-9a-f]{36}"
)
IMPORT_ARN = re.compile(
    r"arn:aws:dynamodb:[^:]+:[^:]+:table/([a-zA-Z0-9_.-]+)/import/[-0-9a-f]{36}"
)
DATA_FOLDER = "AWSDynamoDB"
MANIFEST = "manifest-summary.json"
# Files an import reads at most, so that a folder of many small files cannot stall a call.
MAX_FILES = 1000


def _validation(message: str) -> Refused:
    return Refused("ValidationException", message, 400)


def _root() -> Path:
    folder = dynamo_settings().export_dir
    if not folder:
        raise _validation("Exports and imports need a file folder on this server, and none is set.")
    return Path(folder).resolve()


def _prefix_parts(text: str | None) -> list[str]:
    """A key prefix as folder names. Anything that is not a plain name is refused."""
    parts = [part for part in (text or "").split("/") if part]
    for part in parts:
        if SEGMENT.fullmatch(part) is None or part in (".", ".."):
            raise _validation(
                "A key prefix is made of plain names, without dots-only or other marks."
            )
    return parts


def _folder(bucket: str, prefix: list[str]) -> Path:
    """The folder of a bucket and prefix, checked to sit under the file folder."""
    if BUCKET.fullmatch(bucket) is None:
        raise _validation("The bucket name is not a valid S3 bucket name.")
    root = _root()
    path = root.joinpath(bucket, *prefix).resolve()
    if not path.is_relative_to(root):
        raise _validation("The bucket and prefix point outside the file folder.")
    return path


def _key(prefix: list[str], *rest: str) -> str:
    return "/".join([*prefix, *rest])


def _export_arn(ask: Ask, name: str, export_id: str) -> str:
    return f"{table_arn(ask, name)}/export/{export_id}"


def _import_arn(ask: Ask, name: str, import_id: str) -> str:
    return f"{table_arn(ask, name)}/import/{import_id}"


def _refuse_unbuilt(params: dict[str, Any], names: dict[str, Any]) -> None:
    """A parameter that asks for a feature this server does not hold is refused, not ignored."""
    for name, default in names.items():
        if name in params and params[name] not in (None, default):
            raise _validation(f"{name} is not built on this server.")


def _epoch(value: Any) -> datetime | None:
    return None if value is None else epoch_time(value)


def _export_summary(row: Any) -> Body:
    """An export as ListExports shows it. Only full exports exist here, so that is the type."""
    return {"ExportArn": row.arn, "ExportStatus": row.status, "ExportType": "FULL_EXPORT"}


def _export_body(row: DynamoExport) -> Body:
    body: Body = {
        "ExportArn": row.arn,
        "ExportStatus": row.status,
        "TableArn": row.table_arn,
        "ExportFormat": "DYNAMODB_JSON",
        "ExportType": "FULL_EXPORT",
        "S3Bucket": row.bucket,
        "S3Prefix": row.prefix,
        "ExportManifest": _key([row.prefix] if row.prefix else [], row.manifest_key),
        "StartTime": row.started_at.timestamp(),
        "EndTime": row.ended_at.timestamp(),
        "ItemCount": row.item_count,
        "BilledSizeBytes": row.size_bytes,
    }
    if row.export_time is not None:
        body["ExportTime"] = row.export_time.timestamp()
    if row.client_token is not None:
        body["ClientToken"] = row.client_token
    return body


def _import_body(row: DynamoImport) -> Body:
    body: Body = {
        "ImportArn": row.arn,
        "ImportStatus": row.status,
        "TableArn": row.table_arn,
        "S3BucketSource": {"S3Bucket": row.bucket, "S3KeyPrefix": row.prefix},
        "InputFormat": row.input_format,
        "InputCompressionType": row.compression,
        "ImportedItemCount": row.item_count,
        "ProcessedItemCount": row.item_count,
        "ErrorCount": 0,
        "ProcessedSizeBytes": row.size_bytes,
        "StartTime": row.started_at.timestamp(),
        "EndTime": row.ended_at.timestamp(),
    }
    if row.client_token is not None:
        body["ClientToken"] = row.client_token
    return body


def _write(folder: Path, items: list[dict[str, Any]]) -> tuple[str, int]:
    """Writes the items as one gzip data file and the manifest. Returns the data file's name and
    size."""
    data = folder / "data"
    data.mkdir(parents=True, exist_ok=False)
    target = data / "00000000.json.gz"
    with gzip.open(target, "wb") as out:
        for item in items:
            out.write(
                json.dumps({"Item": item}, separators=(",", ":"), default=str).encode() + b"\n"
            )
    size = target.stat().st_size
    summary = {
        "version": "2020-06-30",
        "itemCount": len(items),
        "outputFormat": "DYNAMODB_JSON",
        "dataFiles": ["data/00000000.json.gz"],
    }
    (folder / MANIFEST).write_text(json.dumps(summary, separators=(",", ":")))
    return "data/00000000.json.gz", size


async def export_table(ask: Ask) -> Body:
    """ExportTableToPointInTime: the table's items, or its items at ExportTime, as files."""
    params = ask.params
    table = await table_named(
        ask, text_param(params, "TableArn", required=True, low=1, high=1024) or ""
    )
    bucket = text_param(params, "S3Bucket", required=True, low=3, high=63) or ""
    prefix = _prefix_parts(text_param(params, "S3Prefix", low=0, high=1024))
    _refuse_unbuilt(
        params,
        {
            "S3SseAlgorithm": None,
            "S3SseKmsKeyId": None,
            "IncrementalExportSpecification": None,
            "FilterSpecification": None,
            "S3BucketOwner": None,
            "ExportType": "FULL_EXPORT",
            "ExportFormat": "DYNAMODB_JSON",
        },
    )
    token = text_param(params, "ClientToken", low=1, high=64)
    if token is not None:
        found = await _by_token(ask, DynamoExport, table.name, token)
        if found is not None:
            return {"ExportDescription": _export_body(found)}
    when = _epoch(params.get("ExportTime"))
    if when is not None:
        window = ask.now - timedelta(days=dynamo_settings().history_days)
        if when > ask.now or when < window:
            raise _validation("ExportTime is outside the point-in-time history of this table.")
    count = await ask.session.scalar(
        select(func.count()).select_from(DynamoItem).where(DynamoItem.table_id == table.id)
    )
    cap = dynamo_settings().file_max_items
    if (count or 0) > cap:
        raise Refused(
            "LimitExceededException",
            f"The table holds more items than the {cap} this server exports at once.",
            400,
        )
    if when is None or when >= ask.now:
        rows = await ask.session.execute(
            select(DynamoItem.attrs).where(DynamoItem.table_id == table.id)
        )
        items = [attrs for (attrs,) in rows.all()]
    else:
        items = await _state_at(ask, table, when)
    export_id = str(uuid.uuid4())
    folder = _folder(bucket, prefix) / DATA_FOLDER / export_id
    folder.parent.mkdir(parents=True, exist_ok=True)
    _data_name, size = _write(folder, items)
    row = DynamoExport(
        arn=_export_arn(ask, table.name, export_id),
        table_name=table.name,
        table_arn=table_arn(ask, table.name),
        bucket=bucket,
        prefix=_key(prefix),
        manifest_key=_key([DATA_FOLDER, export_id], MANIFEST),
        export_time=when,
        item_count=len(items),
        size_bytes=size,
        status="COMPLETED",
        client_token=token,
        started_at=ask.now,
        ended_at=ask.now,
    )
    ask.session.add(row)
    await ask.session.flush()
    return {"ExportDescription": _export_body(row)}


async def _by_token(ask: Ask, model: Any, name: str, token: str) -> Any:
    found = await ask.session.execute(
        select(model).where(model.table_name == name, model.client_token == token)
    )
    return found.scalar_one_or_none()


async def _named_row(ask: Ask, model: Any, pattern: re.Pattern[str], arn: str, error: str) -> Any:
    """The row of an export or import ARN, when the key may use its table."""
    found = pattern.fullmatch(arn)
    if found is None:
        raise _validation(f"The {error} ARN is not one of this server's.")
    may_use(ask, found.group(1))
    row = (await ask.session.execute(select(model).where(model.arn == arn))).scalar_one_or_none()
    if row is None:
        raise Refused(
            f"{error.capitalize()}NotFoundException", f"{error.capitalize()} not found.", 400
        )
    return row


async def describe_export(ask: Ask) -> Body:
    arn = text_param(ask.params, "ExportArn", required=True, low=37, high=1024) or ""
    row = await _named_row(ask, DynamoExport, EXPORT_ARN, arn, "export")
    return {"ExportDescription": _export_body(row)}


async def _page(ask: Ask, model: Any, size_key: str) -> Body:
    """One page of exports or imports, in ARN order, of the tables the key may use."""
    table_given = text_param(ask.params, "TableArn", low=1, high=1024)
    size = int_param(ask.params, size_key, 1, 25) or 25
    token = text_param(ask.params, "NextToken", low=1, high=1024)
    statement = select(model)
    if table_given is not None:
        name = table_name_from(ask, table_given)
        may_use(ask, name)
        statement = statement.where(model.table_name == name)
    elif ask.caller.table_prefix is None:
        return {"ImportSummaryList": []} if model is DynamoImport else {"ExportSummaries": []}
    else:
        statement = statement.where(
            model.table_name.startswith(ask.caller.table_prefix, autoescape=True)
        )
    if token is not None:
        statement = statement.where(model.arn > token)
    rows = list(
        (await ask.session.execute(statement.order_by(model.arn).limit(size + 1))).scalars()
    )
    shown = rows[:size]
    body: Body = {}
    if len(rows) > size and shown:
        body["NextToken"] = shown[-1].arn
    if model is DynamoExport:
        body["ExportSummaries"] = [_export_summary(row) for row in shown]
    else:
        body["ImportSummaryList"] = [
            {
                "ImportArn": row.arn,
                "ImportStatus": row.status,
                "InputFormat": row.input_format,
                "TableArn": row.table_arn,
            }
            for row in shown
        ]
    return body


async def list_exports(ask: Ask) -> Body:
    return await _page(ask, DynamoExport, "MaxResults")


def _files(folder: Path, compression: str) -> list[Path]:
    """The data files under a folder, in name order, at most MAX_FILES of them."""
    if not folder.is_dir():
        raise _validation("No files are in the folder the import names.")
    suffix = ".json.gz" if compression == "GZIP" else ".json"
    found = (
        path
        for path in folder.rglob("*")
        if path.is_file() and path.name != MANIFEST and path.name.endswith(suffix)
    )
    files = sorted(itertools.islice(found, MAX_FILES + 1))
    if len(files) > MAX_FILES:
        raise Refused(
            "LimitExceededException", "The folder holds more files than an import reads.", 400
        )
    return files


def _once(seen: set[tuple[str, str]], parts: keys.KeyParts) -> None:
    """Refuses a key the files already gave. The text of the key is compared, so 1 and 1.0, which
    are one key, are caught; two items of one key cannot both be imported."""
    marker = (parts.hk_text, parts.rk_key)
    if marker in seen:
        raise _validation("The files hold one key twice, which an import does not accept.")
    seen.add(marker)


def _read(path: Path, compression: str, limit: int) -> list[dict[str, Any]]:
    """The items of one file. Reading stops at the byte limit, so a large file cannot fill
    memory."""
    opener = gzip.open if compression == "GZIP" else open
    items: list[dict[str, Any]] = []
    read = 0
    with opener(path, "rb") as handle:
        while True:
            # At most one byte past the limit is read per line, so one long line cannot fill memory.
            line = handle.readline(limit + 1)
            if not line:
                break
            read += len(line)
            if read > limit:
                raise Refused(
                    "LimitExceededException",
                    "An import file is larger than this server reads.",
                    400,
                )
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except (ValueError, RecursionError):
                raise _validation("An import file has a line that is not JSON.") from None
            item = data.get("Item") if isinstance(data, dict) else None
            if not isinstance(item, dict):
                raise _validation("An import file line is not an Item object.")
            items.append(item)
    return items


async def import_table(ask: Ask) -> Body:
    """ImportTable: a new table, filled from the files in a folder. One call, one transaction."""
    params = ask.params
    _refuse_unbuilt(params, {"InputFormatOptions": None})
    source = object_param(params, "S3BucketSource", required=True) or {}
    _refuse_unbuilt(source, {"S3BucketOwner": None})
    bucket = source.get("S3Bucket")
    if not isinstance(bucket, str):
        raise _validation("S3BucketSource needs S3Bucket.")
    raw_prefix = source.get("S3KeyPrefix")
    prefix = _prefix_parts(raw_prefix if isinstance(raw_prefix, str) else None)
    input_format = text_param(params, "InputFormat", required=True, low=1, high=16) or ""
    if input_format != "DYNAMODB_JSON":
        raise _validation("Only DYNAMODB_JSON input is built on this server.")
    compression = text_param(params, "InputCompressionType", low=1, high=8) or "NONE"
    if compression not in ("GZIP", "NONE"):
        raise _validation("Only GZIP and NONE compression are built on this server.")
    creation = object_param(params, "TableCreationParameters", required=True) or {}
    creation_name = creation.get("TableName")
    if not isinstance(creation_name, str):
        raise _validation("TableCreationParameters needs TableName.")
    name = table_name_from(ask, creation_name)
    may_use(ask, name)
    token = text_param(params, "ClientToken", low=1, high=64)
    if token is not None:
        found = await _by_token(ask, DynamoImport, name, token)
        if found is not None:
            return {"ImportTableDescription": _import_body(found)}
    folder = _folder(bucket, prefix)
    cap = dynamo_settings().file_max_items
    items: list[dict[str, Any]] = []
    for path in _files(folder, compression):
        try:
            items.extend(_read(path, compression, dynamo_settings().file_max_bytes))
        except (OSError, EOFError):
            # A file that is not the compression the import names, such as plain text read as GZIP.
            raise _validation(
                "An import file is not in the compression the import names."
            ) from None
        if len(items) > cap:
            raise Refused(
                "LimitExceededException",
                f"The files hold more than the {cap} items this server imports at once.",
                400,
            )
    started = ask.now
    await tables.create_table(Ask(ask.call, ask.caller, {**creation, "TableName": name}))
    table = await table_named(ask, name, lock=True)
    indexes = await indexes_of(ask.session, table)
    store = Store(ask.session, table, indexes, ask.now)
    seen: set[tuple[str, str]] = set()
    size = 0
    for item in items:
        parts = keys.parts_from_item(table, item)
        _once(seen, parts)
        size += len(json.dumps(item, separators=(",", ":")))
        row = await store.lock_row(parts)
        await store.commit(parts, row, types.check_item(item))
    record = DynamoImport(
        arn=_import_arn(ask, name, str(uuid.uuid4())),
        table_name=name,
        table_arn=table_arn(ask, name),
        bucket=bucket,
        prefix=_key(prefix),
        input_format=input_format,
        compression=compression,
        item_count=len(items),
        size_bytes=size,
        status="COMPLETED",
        client_token=token,
        started_at=started,
        ended_at=ask.now,
    )
    ask.session.add(record)
    await ask.session.flush()
    return {"ImportTableDescription": _import_body(record)}


async def describe_import(ask: Ask) -> Body:
    arn = text_param(ask.params, "ImportArn", required=True, low=37, high=1024) or ""
    row = await _named_row(ask, DynamoImport, IMPORT_ARN, arn, "import")
    return {"ImportTableDescription": _import_body(row)}


async def list_imports(ask: Ask) -> Body:
    return await _page(ask, DynamoImport, "PageSize")
