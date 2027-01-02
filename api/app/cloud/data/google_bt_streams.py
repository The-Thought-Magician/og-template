"""Bigtable's change streams: ReadChangeStream replays a table's change log in order, and
GenerateInitialChangeStreamPartitions names the one partition that covers every row.

One machine keeps one partition, so it is never split or merged. A read returns at most
ROWS_PER_CALL logged writes, then a heartbeat, then a close message. The close carries a
continuation token; the client opens the stream again with it to read on. The cloud keeps one
stream open instead; that difference is written in the docs as not confirmed.
"""

import base64
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.call import Call, Refused
from app.cloud.data import google_bt_cells as cells_db
from app.cloud.data.google_bt_cells import EPOCH, micros
from app.cloud.data.google_names import Scope
from app.cloud.data.google_values import b64, b64_text, micros_of, time_text
from app.cloud.data.tables_google import (
    BigtableChangeLog,
    BigtableCluster,
    BigtableInstance,
    BigtableTable,
)

ROWS_PER_CALL = 500
OK_STATUS = {"code": 0}


def _off() -> Refused:
    return Refused("FAILED_PRECONDITION", "Change streams are not on for this table.", 400)


async def _streamed_table(
    session: AsyncSession, caller: Scope, name: str
) -> tuple[BigtableInstance, BigtableTable]:
    instance, table = await cells_db.table_row(session, caller, name)
    if table.change_stream_retention is None:
        raise _off()
    return instance, table


def _token(table: BigtableTable, position: int) -> str:
    """An opaque token: the table and the log position the next read starts after."""
    return base64.urlsafe_b64encode(f"{table.id}:{position}".encode()).decode("ascii")


def _parse_token(table: BigtableTable, text: Any) -> int | None:
    if not isinstance(text, str):
        return None
    try:
        table_id, position = (
            base64.urlsafe_b64decode(text.encode("ascii")).decode("ascii").split(":")
        )
        if int(table_id) != table.id or int(position) < 0:
            return None
        return int(position)
    except ValueError:
        return None


def _start(request: dict[str, Any], table: BigtableTable) -> tuple[int, int | None]:
    """Where a read starts: after a continuation token's position, or at a start time."""
    tokens = (request.get("continuationTokens") or {}).get("tokens") or []
    if tokens:
        if len(tokens) != 1:
            raise cells_db.bad("One continuation token is sent here; the partition is not split.")
        position = _parse_token(table, tokens[0].get("token"))
        if position is None:
            raise Refused(
                "INVALID_ARGUMENT", "The continuation token is not valid for this table.", 400
            )
        return position, None
    if not request.get("startTime"):
        raise cells_db.bad("A change stream read needs a start time or a continuation token.")
    return 0, micros(micros_of(request["startTime"]))


def _range_clauses(row_range: dict[str, Any]) -> list[Any]:
    """The row range of the partition, as conditions on the log's row keys."""
    column = BigtableChangeLog.row_key
    clauses: list[Any] = []
    if "startKeyClosed" in row_range:
        clauses.append(column >= b64(row_range["startKeyClosed"]))
    if "startKeyOpen" in row_range:
        clauses.append(column > b64(row_range["startKeyOpen"]))
    if "endKeyClosed" in row_range:
        clauses.append(column <= b64(row_range["endKeyClosed"]))
    if "endKeyOpen" in row_range:
        clauses.append(column < b64(row_range["endKeyOpen"]))
    return clauses


async def _cluster_id(session: AsyncSession, instance: BigtableInstance) -> str:
    """The cluster a write is reported from: the first cluster by name."""
    found = await session.scalar(
        select(BigtableCluster.cluster_id)
        .where(BigtableCluster.instance_id == instance.id)
        .order_by(BigtableCluster.cluster_id)
        .limit(1)
    )
    return found or ""


def _data_change(row: BigtableChangeLog, cluster: str, table: BigtableTable) -> dict[str, Any]:
    when = EPOCH + timedelta(microseconds=row.commit_ts)
    return {
        "dataChange": {
            "type": "USER",
            "sourceClusterId": cluster,
            "rowKey": b64_text(row.row_key),
            "commitTimestamp": time_text(when),
            "tiebreaker": 0,
            "chunks": [{"mutation": mutation} for mutation in row.mutations],
            "done": True,
            "token": _token(table, row.id),
        }
    }


async def read_change_stream(
    call: Call, caller: Scope, request: dict[str, Any]
) -> list[dict[str, Any]]:
    """Answers the logged writes after the start, in order, then a heartbeat and a close."""
    instance, table = await _streamed_table(call.session, caller, request.get("tableName", ""))
    row_range = (request.get("partition") or {}).get("rowRange") or {}
    partition = {"rowRange": row_range}
    after, start = _start(request, table)
    end = micros(micros_of(request["endTime"])) if request.get("endTime") else None
    clauses = [BigtableChangeLog.table_id == table.id, BigtableChangeLog.id > after]
    clauses += _range_clauses(row_range)
    if start is not None:
        clauses.append(BigtableChangeLog.commit_ts >= start)
    if end is not None:
        clauses.append(BigtableChangeLog.commit_ts < end)
    rows = (
        (
            await call.session.execute(
                select(BigtableChangeLog)
                .where(and_(*clauses))
                .order_by(BigtableChangeLog.id)
                .limit(ROWS_PER_CALL)
            )
        )
        .scalars()
        .all()
    )
    cluster = await _cluster_id(call.session, instance)
    out = [_data_change(row, cluster, table) for row in rows]
    token = _token(table, rows[-1].id if rows else after)
    out.append(
        {
            "heartbeat": {
                "continuationToken": {"partition": partition, "token": token},
                "estimatedLowWatermark": time_text(call.now),
            }
        }
    )
    # The stream has finished when its end time has passed and this read reached the last row.
    finished = end is not None and micros(call.now) >= end and len(rows) < ROWS_PER_CALL
    tokens = [] if finished else [{"partition": partition, "token": token}]
    out.append(
        {
            "closeStream": {
                "status": OK_STATUS,
                "continuationTokens": tokens,
                "newPartitions": [],
            }
        }
    )
    return out


async def generate_initial_partitions(
    call: Call, caller: Scope, request: dict[str, Any]
) -> list[dict[str, Any]]:
    """One partition with no row range, which means every row."""
    await _streamed_table(call.session, caller, request.get("tableName", ""))
    return [{"partition": {"rowRange": {}}}]
