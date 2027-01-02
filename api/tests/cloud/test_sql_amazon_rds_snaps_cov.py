"""RDS snapshots over the server's own routes, with a fake container driver: a name taken twice, the
kinds of snapshot that can be asked for, the filter by instance, the names a key without a prefix
sees, and a snapshot that a restore is still reading. Also a snapshot with no backup volume."""

from types import SimpleNamespace
from typing import Any, cast

from app.cloud.sql import amazon_rds_snaps
from app.cloud.sql.amazon_common import Ask
from app.cloud.sql.amazon_query import Params

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)
from .test_sql_amazon_snapshots_http import (  # noqa: F401  (the fake driver and its fixture)
    FakeDriver,
    backup_of,
    fake,
    make_instance,
    make_snapshot,
)


async def test_a_snapshot_name_taken_twice_is_refused_the_second_time(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-twice")
    assert (await make_snapshot(sql, "db-twice", "db-twice-1")).status == 200
    again = await make_snapshot(sql, "db-twice", "db-twice-1")
    assert again.status == 400
    assert again.code() == "DBSnapshotAlreadyExists"


async def test_an_unknown_snapshot_type_is_refused(sql: SimpleNamespace) -> None:
    reply = await ask(sql.keyed, "rds", "DescribeDBSnapshots", SnapshotType="shared")
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"


async def test_automated_snapshots_are_none_because_there_are_no_automatic_backups(
    sql: SimpleNamespace,
) -> None:
    reply = await ask(sql.keyed, "rds", "DescribeDBSnapshots", SnapshotType="automated")
    assert reply.status == 200
    assert reply.root.findall(".//{*}DBSnapshot") == []


async def test_snapshots_are_filtered_by_the_instance_they_came_from(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-src-a")
    await make_instance(sql, "db-src-b")
    made_a = await make_snapshot(sql, "db-src-a", "db-src-a-1")
    assert made_a.status == 200, made_a.text("Message")
    await make_snapshot(sql, "db-src-b", "db-src-b-1")
    only_a = await ask(sql.keyed, "rds", "DescribeDBSnapshots", DBInstanceIdentifier="db-src-a")
    names = [
        node.findtext("{*}DBSnapshotIdentifier") for node in only_a.root.findall(".//{*}DBSnapshot")
    ]
    assert names == ["db-src-a-1"]


async def test_a_key_with_no_prefix_sees_no_snapshots(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-hidden")
    await make_snapshot(sql, "db-hidden", "db-hidden-1")
    reply = await ask(sql.keyed, "rds", "DescribeDBSnapshots")
    assert "db-hidden-1" in [node.text for node in reply.root.findall(".//{*}DBSnapshotIdentifier")]
    none = await ask(sql.bare, "rds", "DescribeDBSnapshots")
    assert none.status == 200
    assert none.root.findall(".//{*}DBSnapshot") == []


async def test_a_snapshot_that_a_restore_is_reading_cannot_be_deleted(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-reading")
    await make_snapshot(sql, "db-reading", "db-reading-1")
    restored = await ask(
        sql.keyed,
        "rds",
        "RestoreDBInstanceFromDBSnapshot",
        DBInstanceIdentifier="db-reading-copy",
        DBSnapshotIdentifier="db-reading-1",
    )
    assert restored.status == 200, restored.text("Message")
    reply = await ask(sql.keyed, "rds", "DeleteDBSnapshot", DBSnapshotIdentifier="db-reading-1")
    assert reply.status == 400
    assert reply.code() == "InvalidDBSnapshotState"


class _Session:
    """Answers each scalar in order and records each delete."""

    def __init__(self, answers: list[Any]) -> None:
        self.answers = answers
        self.deleted: list[object] = []

    async def scalar(self, statement: object) -> Any:
        return self.answers.pop(0)

    async def delete(self, row: object) -> None:
        self.deleted.append(row)

    async def flush(self) -> None:
        return None


async def test_deleting_a_snapshot_with_no_backup_volume_removes_the_row_and_no_volume() -> None:
    row = SimpleNamespace(
        name="db-bare-1",
        source="db-bare",
        created_at=None,
        engine="postgres",
        storage_gb=20,
        status="available",
        engine_version="17",
        master_user="admin",
        db_name="appdb",
        tags={},
        volume=None,
        file="snap-1.dump",
    )
    session = _Session([row, None])
    call = SimpleNamespace(
        session=session,
        settings=SimpleNamespace(cloud_region="us-east-1", cloud_account_id="000000000000"),
        now=None,
    )
    caller = SimpleNamespace(sql_prefix="db-")
    ask_ = Ask(
        call=cast(Any, call),
        caller=cast(Any, caller),
        params=Params({"DBSnapshotIdentifier": "db-bare-1"}),
        kind="rds",
    )
    reply = await amazon_rds_snaps.delete_db_snapshot(ask_)
    assert reply["DBSnapshot"]["Status"] == "deleted"
    assert session.deleted == [row]


async def test_a_backup_volume_with_another_snapshot_in_it_stays_when_one_snapshot_goes(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-two-snaps")
    await make_snapshot(sql, "db-two-snaps", "db-two-1")
    await make_snapshot(sql, "db-two-snaps", "db-two-2")
    dropped = await ask(sql.keyed, "rds", "DeleteDBSnapshot", DBSnapshotIdentifier="db-two-1")
    assert dropped.status == 200, dropped.text("Message")
    assert ("volume_remove", backup_of(fake)) not in fake.calls
    assert (
        await ask(sql.keyed, "rds", "DescribeDBSnapshots", DBSnapshotIdentifier="db-two-2")
    ).status == 200
