"""Bigtable's data calls: ReadRows, SampleRowKeys, MutateRow, MutateRows, CheckAndMutateRow,
ReadModifyWriteRow and PingAndWarm.

Each call takes the JSON form of its request and gives the JSON form of its answer. ReadRows
answers a stream of responses, each with CellChunk records; the official client puts the rows
back together from them.
"""

from typing import Any

from sqlalchemy import and_, func, or_, select, text, true
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data import google_bt_changes as changes
from app.cloud.data import google_bt_filters as flt
from app.cloud.data import google_bt_views as views
from app.cloud.data.google_bt_cells import micros
from app.cloud.data.google_bt_numbers import whole
from app.cloud.data.google_names import GRPC_CODE, Scope, allowed, instance_parts
from app.cloud.data.google_values import b64, b64_text
from app.cloud.data.settings_google import load as load_settings
from app.cloud.data.tables_google import BigtableCell

MAX_MUTATIONS = 100_000
MAX_SAMPLES = 100


def _refuse_views(request: dict[str, Any], allow_authorized: bool = False) -> None:
    """Materialized views run SQL, so they are refused; an authorized view is read only by
    ReadRows, which applies its subset."""
    if request.get("materializedViewName"):
        raise Refused("UNIMPLEMENTED", "Materialized views are not built on this server.", 501)
    if request.get("authorizedViewName") and not allow_authorized:
        raise Refused(
            "UNIMPLEMENTED", "Reading an authorized view is only built for ReadRows.", 501
        )


async def _time_limit(session: AsyncSession, call: Call) -> None:
    ms = int(load_settings().google_data_time_limit * 1000)
    await session.execute(text(f"SET LOCAL statement_timeout = {ms}"))


def _row_clause(rows: dict[str, Any]) -> Any:
    """The SQL condition of a RowSet. No keys and no ranges means every row."""
    clauses: list[Any] = [BigtableCell.row_key == b64(key) for key in rows.get("rowKeys", [])]
    for rng in rows.get("rowRanges", []):
        parts: list[Any] = []
        if "startKeyClosed" in rng:
            parts.append(BigtableCell.row_key >= b64(rng["startKeyClosed"]))
        if "startKeyOpen" in rng:
            parts.append(BigtableCell.row_key > b64(rng["startKeyOpen"]))
        if "endKeyClosed" in rng:
            parts.append(BigtableCell.row_key <= b64(rng["endKeyClosed"]))
        if "endKeyOpen" in rng:
            parts.append(BigtableCell.row_key < b64(rng["endKeyOpen"]))
        clauses.append(_all(parts))
    return or_(*clauses) if clauses else None


def _all(parts: list[Any]) -> Any:
    return and_(*parts) if parts else true()


async def _scan_groups(
    session: AsyncSession, table_id: int, clause: Any, scan_limit: int
) -> list[tuple[bytes, list[flt.Cell]]]:
    """The cells of the table in the range, grouped by row, in row-key order."""
    stmt = select(BigtableCell).where(BigtableCell.table_id == table_id)
    if clause is not None:
        stmt = stmt.where(clause)
    stmt = stmt.order_by(BigtableCell.row_key)
    groups: list[tuple[bytes, list[flt.Cell]]] = []
    scanned = 0
    result = await session.stream_scalars(stmt)
    async for cell_row in result:
        scanned += 1
        if scanned > scan_limit:
            raise Refused(
                "RESOURCE_EXHAUSTED",
                "The read touches more cells than this server allows in one call. Narrow it.",
                429,
            )
        cell = cells_db.to_cell(cell_row)
        if groups and groups[-1][0] == cell_row.row_key:
            groups[-1][1].append(cell)
        else:
            groups.append((cell_row.row_key, [cell]))
    return groups


async def read_rows(call: Call, caller: Scope, request: dict[str, Any]) -> list[dict[str, Any]]:
    _refuse_views(request, allow_authorized=True)
    subset: dict[str, Any] | None = None
    if request.get("authorizedViewName"):
        table, subset = await views.view_table(call.session, caller, request["authorizedViewName"])
    else:
        _, table = await cells_db.table_row(call.session, caller, request.get("tableName", ""))
    await _time_limit(call.session, call)
    now = micros(call.now)
    clause = _row_clause(request.get("rows") or {})
    groups = await _scan_groups(
        call.session, table.id, clause, load_settings().google_data_scan_limit
    )
    if request.get("reversed"):
        groups.reverse()
    limit = whole(request.get("rowsLimit") or 0, "rowsLimit")
    out: list[dict[str, Any]] = []
    last_key = b""
    returned = 0
    returned_last: bytes | None = None
    for row_key, raw in groups:
        last_key = row_key
        if subset is not None and not views.row_allowed(subset, row_key):
            continue
        shown = cells_db.shown(table, raw, now)
        if subset is not None:
            shown = views.cells_allowed(subset, shown)
        passed = (
            await flt.apply(request["filter"], shown, row_key) if request.get("filter") else shown
        )
        if passed:
            out.append({"chunks": cells_db.chunks_of(row_key, passed)})
            returned += 1
            returned_last = row_key
        if limit and returned >= limit:
            break
    # The last key scanned is sent only when no row was returned for it: a client reads a scanned
    # key that repeats its last row as out of order.
    if returned_last != last_key:
        out.append({"lastScannedRowKey": b64_text(last_key)})
    return out


async def sample_row_keys(
    call: Call, caller: Scope, request: dict[str, Any]
) -> list[dict[str, Any]]:
    """About 100 row keys with the byte offset of each, spread over the table."""
    _refuse_views(request)
    _, table = await cells_db.table_row(call.session, caller, request.get("tableName", ""))
    await _time_limit(call.session, call)
    stmt = (
        select(BigtableCell.row_key, func.sum(func.length(BigtableCell.value)))
        .where(BigtableCell.table_id == table.id)
        .group_by(BigtableCell.row_key)
        .order_by(BigtableCell.row_key)
        .limit(load_settings().google_data_scan_limit + 1)
    )
    sizes = list((await call.session.execute(stmt)).all())
    if len(sizes) > load_settings().google_data_scan_limit:
        raise Refused("RESOURCE_EXHAUSTED", "The table has too many rows to sample at once.", 429)
    every = max(1, len(sizes) // MAX_SAMPLES)
    out: list[dict[str, Any]] = []
    offset = 0
    for index, (row_key, size) in enumerate(sizes):
        offset += int(size or 0)
        if index % every == every - 1 or index == len(sizes) - 1:
            out.append({"rowKey": b64_text(row_key), "offsetBytes": str(offset)})
    return out


def _check_count(items: list[Any]) -> None:
    if len(items) > MAX_MUTATIONS:
        raise Refused("INVALID_ARGUMENT", "At most 100,000 mutations in one call.", 400)


async def mutate_row(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    _, table = await cells_db.table_row(call.session, caller, request.get("tableName", ""))
    mutations = request.get("mutations") or []
    if not mutations:
        raise cells_db.bad("A row mutation needs at least one mutation.")
    _check_count(mutations)
    row_key = b64(request.get("rowKey", ""))
    await cells_db.lock_row(call.session, table, row_key)
    await cells_db.apply_mutations(call.session, table, row_key, mutations, micros(call.now))
    return {}


async def mutate_rows(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Each row is atomic; the batch is not. A row that fails is listed, the rest still apply."""
    _, table = await cells_db.table_row(call.session, caller, request.get("tableName", ""))
    entries = request.get("entries") or []
    _check_count(entries)
    statuses: list[dict[str, Any]] = []
    now = micros(call.now)
    for index, entry in enumerate(entries):
        try:
            mutations = entry.get("mutations") or []
            if not mutations:
                raise cells_db.bad("A row mutation needs at least one mutation.")
            async with call.session.begin_nested():
                row_key = b64(entry.get("rowKey", ""))
                await cells_db.lock_row(call.session, table, row_key)
                await cells_db.apply_mutations(call.session, table, row_key, mutations, now)
            statuses.append({"index": str(index), "status": {"code": 0}})
        except Refused as refused:
            statuses.append(
                {
                    "index": str(index),
                    "status": {
                        "code": GRPC_CODE.get(refused.code, 2),
                        "message": refused.message,
                    },
                }
            )
    return {"entries": statuses}


async def check_and_mutate(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    _, table = await cells_db.table_row(call.session, caller, request.get("tableName", ""))
    row_key = b64(request.get("rowKey", ""))
    await cells_db.lock_row(call.session, table, row_key)
    now = micros(call.now)
    current = cells_db.shown(table, await cells_db.row_cells(call.session, table, row_key), now)
    predicate = request.get("predicateFilter")
    passed = await flt.apply(predicate, current, row_key) if predicate else current
    matched = bool(passed)
    chosen = request.get("trueMutations") if matched else request.get("falseMutations")
    _check_count((request.get("trueMutations") or []) + (request.get("falseMutations") or []))
    if chosen:
        await cells_db.apply_mutations(call.session, table, row_key, chosen, now)
    return {"predicateMatched": matched}


async def read_modify_write(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Appends to or adds to cells, and answers the cells it changed."""
    _, table = await cells_db.table_row(call.session, caller, request.get("tableName", ""))
    rules = request.get("rules") or []
    if not rules:
        raise cells_db.bad("A read-modify-write needs at least one rule.")
    row_key = b64(request.get("rowKey", ""))
    await cells_db.lock_row(call.session, table, row_key)
    now = micros(call.now)
    current: dict[tuple[str, bytes], flt.Cell] = {}
    for cell in cells_db.shown(table, await cells_db.row_cells(call.session, table, row_key), now):
        known = current.get((cell.family, cell.qualifier))
        if known is None or cell.ts > known.ts:
            current[(cell.family, cell.qualifier)] = cell
    changed: dict[tuple[str, bytes, int], flt.Cell] = {}
    written: list[dict[str, Any]] = []
    for rule in rules:
        family = rule.get("familyName", "")
        qualifier = b64(rule.get("columnQualifier", ""))
        latest = current.get((family, qualifier))
        ts = max(now, latest.ts) if latest else now
        if table.granularity == "MILLIS":
            ts = ts // 1000 * 1000
        if "appendValue" in rule:
            old = latest.value if latest else b""
            value = old + b64(rule["appendValue"])
        elif "incrementAmount" in rule:
            old = (
                int.from_bytes(latest.value, "big", signed=True)
                if latest and len(latest.value) == 8
                else 0
            )
            total = old + whole(rule["incrementAmount"], "incrementAmount")
            total = ((total + 2**63) % 2**64) - 2**63
            value = total.to_bytes(8, "big", signed=True)
        else:
            raise cells_db.bad("A rule is appendValue or incrementAmount.")
        body = {
            "familyName": family,
            "columnQualifier": b64_text(qualifier),
            "timestampMicros": str(ts),
            "value": b64_text(value),
        }
        await call.session.execute(cells_db.set_cell(table, row_key, body, now))
        cell = flt.Cell(family, qualifier, ts, value)
        current[(family, qualifier)] = cell
        # Two rules on one cell answer one cell with its final value, not each step.
        changed[(family, qualifier, ts)] = cell
        written.append({"setCell": body})
    await changes.record(call.session, table, row_key, written, now)
    await cells_db.apply_mutations(call.session, table, row_key, [], now)
    return {"row": cells_db.row_json(row_key, list(changed.values()))}


async def ping_and_warm(call: Call, caller: Scope, request: dict[str, Any]) -> dict[str, Any]:
    """Keeps a connection warm. Nothing is stored; the instance must exist."""
    project, instance_id = instance_parts(request.get("name", ""))
    allowed(caller.bigtable_prefix, instance_id)
    await cells_db.instance_row(call.session, project, instance_id)
    return {}
