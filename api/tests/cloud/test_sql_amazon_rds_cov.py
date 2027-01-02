"""RDS instances over the server's own routes, with a fake container driver: the parameter group
of an instance and its family, a final snapshot at delete, a size that can only grow, a rename,
stop with a snapshot, reboot, and the refusal of a restore from a snapshot that is not there."""

from types import SimpleNamespace
from typing import Any

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)
from .test_sql_amazon_snapshots_http import (  # noqa: F401  (the fake driver and its fixture)
    FakeDriver,
    fake,
    make_instance,
    settled,
)


async def make_group(sql_: SimpleNamespace, name: str, family: str = "postgres17") -> None:
    made = await ask(
        sql_.keyed,
        "rds",
        "CreateDBParameterGroup",
        DBParameterGroupName=name,
        DBParameterGroupFamily=family,
        Description="settings",
    )
    assert made.status == 200


async def describe(sql_: SimpleNamespace, name: str) -> Any:
    return await ask(sql_.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier=name)


async def test_a_parameter_group_of_another_family_is_refused_for_the_version(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_group(sql, "db-pg17")
    reply = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-old",
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        EngineVersion="16",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
        DBParameterGroupName="db-pg17",
    )
    assert reply.status == 400
    assert reply.code() == "InvalidParameterCombination"


async def test_an_unknown_parameter_group_of_an_instance_is_not_found(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-lost",
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
        DBParameterGroupName="db-missing",
    )
    assert reply.status == 404
    assert reply.code() == "DBParameterGroupNotFound"


async def test_the_parameter_group_of_an_instance_is_shown_by_describe(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_group(sql, "db-shown")
    made = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-shown-one",
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
        DBParameterGroupName="db-shown",
    )
    assert made.status == 200
    await settled(sql, "db-shown-one")
    shown = await describe(sql, "db-shown-one")
    assert shown.text("DBParameterGroupName") == "db-shown"


async def test_a_multi_az_flag_set_to_false_is_accepted(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    made = await ask(
        sql.keyed,
        "rds",
        "CreateDBInstance",
        DBInstanceIdentifier="db-single",
        DBInstanceClass="db.t3.micro",
        Engine="postgres",
        AllocatedStorage="20",
        MasterUsername="admin",
        MasterUserPassword="a-long-password",
        MultiAZ="false",
    )
    assert made.status == 200


async def test_an_unknown_instance_is_not_found(sql: SimpleNamespace) -> None:
    reply = await describe(sql, "db-never")
    assert reply.status == 404
    assert reply.code() == "DBInstanceNotFound"


async def test_delete_without_a_final_snapshot_name_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-keep")
    reply = await ask(sql.keyed, "rds", "DeleteDBInstance", DBInstanceIdentifier="db-keep")
    assert reply.status == 400
    assert reply.code() == "InvalidParameterCombination"
    assert (await describe(sql, "db-keep")).status == 200


async def test_delete_with_a_final_snapshot_keeps_the_snapshot_and_removes_the_instance(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-final")
    deleted = await ask(
        sql.keyed,
        "rds",
        "DeleteDBInstance",
        DBInstanceIdentifier="db-final",
        FinalDBSnapshotIdentifier="db-final-last",
    )
    assert deleted.status == 200
    assert deleted.text("DBInstanceStatus") == "deleting"
    snapshots = await ask(
        sql.keyed, "rds", "DescribeDBSnapshots", DBSnapshotIdentifier="db-final-last"
    )
    assert snapshots.text("DBInstanceIdentifier") == "db-final"
    assert (await describe(sql, "db-final")).code() == "DBInstanceNotFound"


async def test_a_final_snapshot_of_a_stopped_instance_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-halt")
    stopped = await ask(sql.keyed, "rds", "StopDBInstance", DBInstanceIdentifier="db-halt")
    assert stopped.status == 200
    reply = await ask(
        sql.keyed,
        "rds",
        "DeleteDBInstance",
        DBInstanceIdentifier="db-halt",
        FinalDBSnapshotIdentifier="db-halt-last",
    )
    assert reply.status == 400
    assert reply.code() == "InvalidDBInstanceState"


async def test_a_size_can_grow_and_cannot_shrink(sql: SimpleNamespace, fake: FakeDriver) -> None:
    await make_instance(sql, "db-size")
    grown = await ask(
        sql.keyed, "rds", "ModifyDBInstance", DBInstanceIdentifier="db-size", AllocatedStorage="50"
    )
    assert grown.status == 200
    assert grown.text("AllocatedStorage") == "50"
    smaller = await ask(
        sql.keyed, "rds", "ModifyDBInstance", DBInstanceIdentifier="db-size", AllocatedStorage="30"
    )
    assert smaller.status == 400
    assert smaller.code() == "InvalidParameterValue"
    assert "cannot be made smaller" in (smaller.text("Message") or "")


async def test_a_new_parameter_group_is_taken_and_the_instance_is_made_again(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-regroup")
    await make_group(sql, "db-regroup-pg")
    runs_before = len(fake.calls)
    changed = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-regroup",
        DBParameterGroupName="db-regroup-pg",
    )
    assert changed.status == 200
    assert changed.text("DBParameterGroupName") == "db-regroup-pg"
    assert changed.text("DBInstanceStatus") == "modifying"
    made_again = [call[0] for call in fake.calls[runs_before:]]
    assert made_again[:2] == ["remove", "run"]


async def test_a_rename_moves_the_instance_to_the_new_name(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-old-name")
    renamed = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-old-name",
        NewDBInstanceIdentifier="db-new-name",
    )
    assert renamed.status == 200
    assert renamed.text("DBInstanceIdentifier") == "db-new-name"
    assert (await describe(sql, "db-old-name")).code() == "DBInstanceNotFound"
    assert (await describe(sql, "db-new-name")).status == 200


async def test_a_rename_to_a_taken_name_is_refused(sql: SimpleNamespace, fake: FakeDriver) -> None:
    await make_instance(sql, "db-taken-a")
    await make_instance(sql, "db-taken-b")
    reply = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-taken-a",
        NewDBInstanceIdentifier="db-taken-b",
    )
    assert reply.status == 400
    assert reply.code() == "DBInstanceAlreadyExists"


async def test_a_rename_outside_the_key_prefix_is_denied(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-inside")
    reply = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-inside",
        NewDBInstanceIdentifier="other-name",
    )
    assert reply.status == 403
    assert reply.code() == "AccessDenied"


async def test_stop_with_a_snapshot_saves_it_before_the_stop(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-snap-stop")
    reply = await ask(
        sql.keyed,
        "rds",
        "StopDBInstance",
        DBInstanceIdentifier="db-snap-stop",
        DBSnapshotIdentifier="db-snap-stop-1",
    )
    assert reply.status == 200
    assert reply.text("DBInstanceStatus") == "stopped"
    listed = await ask(
        sql.keyed, "rds", "DescribeDBSnapshots", DBSnapshotIdentifier="db-snap-stop-1"
    )
    assert listed.status == 200


async def test_start_needs_a_stopped_instance_and_brings_it_back(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-start")
    early = await ask(sql.keyed, "rds", "StartDBInstance", DBInstanceIdentifier="db-start")
    assert early.status == 400
    assert early.code() == "InvalidDBInstanceState"
    await ask(sql.keyed, "rds", "StopDBInstance", DBInstanceIdentifier="db-start")
    started = await ask(sql.keyed, "rds", "StartDBInstance", DBInstanceIdentifier="db-start")
    assert started.status == 200
    assert started.text("DBInstanceStatus") == "starting"
    assert any(call[0] == "start" for call in fake.calls)


async def test_reboot_stops_and_starts_the_container(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-reboot")
    reply = await ask(sql.keyed, "rds", "RebootDBInstance", DBInstanceIdentifier="db-reboot")
    assert reply.status == 200
    assert reply.text("DBInstanceStatus") == "rebooting"
    kinds = [call[0] for call in fake.calls]
    assert kinds[-2:] == ["stop", "start"]


async def test_a_restore_from_a_snapshot_that_is_not_there_is_not_found(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    reply = await ask(
        sql.keyed,
        "rds",
        "RestoreDBInstanceFromDBSnapshot",
        DBInstanceIdentifier="db-restored",
        DBSnapshotIdentifier="db-gone",
    )
    assert reply.status == 404
    assert reply.code() == "DBSnapshotNotFound"
