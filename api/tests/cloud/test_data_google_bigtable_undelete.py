"""Bigtable's DeleteTable keeps a table for 7 days, so UndeleteTable can bring it back.

The table comes back with its cells. Runs through the HTTP door on Postgres, like the other
Bigtable tests.
"""

from datetime import UTC, datetime, timedelta

from fastapi import FastAPI
from sqlalchemy import func, select, update

from app.cloud.data.google_bt_admin import sweep_tables
from app.cloud.data.tables_google import BigtableTable

from .data_google_support import Google, google, google_on  # noqa: F401
from .test_data_google_bigtable_more import (
    BASE,
    INSTANCE,
    TABLE,
    b64,
    make_table,
    make_world,
    values_of,
)


async def age_every_deletion(cloud: FastAPI, days: int) -> None:
    """Moves every table's deletion time back, so a test can see the window close."""
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(BigtableTable).values(deleted_at=datetime.now(UTC) - timedelta(days=days))
        )


async def test_deleted_table_is_hidden_and_undeleted_with_its_cells(google: Google) -> None:
    await make_world(google)
    await google.ok("DELETE", f"{BASE}/{TABLE}")
    assert await google.refused("GET", f"{BASE}/{TABLE}") == "NOT_FOUND"
    assert await google.refused("POST", f"{BASE}/{TABLE}:readRows", {}) == "NOT_FOUND"
    listed = await google.ok("GET", f"{BASE}/{INSTANCE}/tables")
    assert listed.get("tables", []) == []
    await google.ok("POST", f"{BASE}/{TABLE}:undelete", {})
    rows = await google.ok("POST", f"{BASE}/{TABLE}:readRows", {"rows": {"rowKeys": [b64("r1")]}})
    assert values_of(rows) == [b64("v1")]


async def test_the_name_of_a_deleted_table_stays_taken(google: Google) -> None:
    await make_world(google)
    await google.ok("DELETE", f"{BASE}/{TABLE}")
    assert (
        await google.refused(
            "POST",
            f"{BASE}/{INSTANCE}/tables",
            {
                "tableId": "t1",
                "table": {"columnFamilies": {"cf": {}}},
            },
        )
        == "ALREADY_EXISTS"
    )


async def test_undelete_of_a_live_table_is_not_found(google: Google) -> None:
    await make_world(google)
    assert await google.refused("POST", f"{BASE}/{TABLE}:undelete", {}) == "NOT_FOUND"


async def test_undelete_is_refused_after_seven_days(google: Google, cloud: FastAPI) -> None:
    await make_world(google)
    await google.ok("DELETE", f"{BASE}/{TABLE}")
    await age_every_deletion(cloud, days=8)
    assert await google.refused("POST", f"{BASE}/{TABLE}:undelete", {}) == "FAILED_PRECONDITION"


async def test_sweep_removes_tables_past_the_window_and_keeps_the_rest(
    google: Google, cloud: FastAPI
) -> None:
    await make_world(google)
    await make_table(google, "t2")
    await google.ok("DELETE", f"{BASE}/{TABLE}")
    await google.ok("DELETE", f"{BASE}/{INSTANCE}/tables/t2")
    await age_every_deletion(cloud, days=8)
    await google.ok("POST", f"{BASE}/{INSTANCE}/tables", {"tableId": "t3", "table": {}})
    async with cloud.state.sessions.begin() as session:
        await sweep_tables(session, datetime.now(UTC))
    async with cloud.state.sessions.begin() as session:
        left = await session.scalar(select(func.count()).select_from(BigtableTable))
    assert left == 1
