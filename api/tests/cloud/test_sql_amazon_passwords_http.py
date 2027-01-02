"""RDS over the server's own routes, on the test database, with the fake driver of the snapshot
tests.

A master password reaches the container only in its environment. An instance whose new container
does not start, or whose restore the driver refuses, is `failed` with its data volume kept, and a
later ModifyDBInstance tries it again. Every refusal here has a test. Written, not run.
"""

from types import SimpleNamespace

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)
from .test_sql_amazon_snapshots_http import (  # noqa: F401  (the fake driver and its fixture)
    FakeDriver,
    fake,
    make_instance,
    make_snapshot,
    settled,
)

PASSWORD = "new-long-password-1"


async def test_a_master_password_goes_in_the_environment_and_not_in_argv(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-pw")
    before = len(fake.env_calls)
    changed = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-pw",
        MasterUserPassword=PASSWORD,
    )
    assert changed.status == 200, changed.text("Message")
    assert fake.env_calls[before:] == [{"PW": PASSWORD, "ROLE": "admin", "DB": "postgres"}]
    assert not any(PASSWORD in str(call) for call in fake.calls)


async def test_a_master_password_of_a_stopped_instance_is_refused_with_no_command(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-off")
    await ask(sql.keyed, "rds", "StopDBInstance", DBInstanceIdentifier="db-off")
    before = len(fake.env_calls)
    refused = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-off",
        MasterUserPassword=PASSWORD,
    )
    assert refused.status == 400
    assert len(fake.env_calls) == before


async def test_a_new_size_that_does_not_start_leaves_the_instance_failed_with_its_volume(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-big")
    fake.refuse_run = True
    changed = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-big",
        DBInstanceClass="db.t3.small",
    )
    assert changed.status == 200, changed.text("Message")
    shown = await ask(sql.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier="db-big")
    assert shown.text("DBInstanceStatus") == "failed"
    assert not any(call[0] == "volume_remove" for call in fake.calls)


async def test_a_failed_instance_is_tried_again_and_then_comes_up(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-again")
    fake.refuse_run = True
    await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-again",
        DBInstanceClass="db.t3.small",
    )
    fake.refuse_run = False
    again = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-again",
        DBInstanceClass="db.t3.small",
    )
    assert again.status == 200, again.text("Message")
    await settled(sql, "db-again")
    shown = await ask(sql.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier="db-again")
    assert shown.text("DBInstanceStatus") == "available"


async def test_a_restore_the_driver_refuses_leaves_the_instance_failed_with_its_data(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-src")
    await make_snapshot(sql, "db-src", "db-snap-f")
    fake.refuse_restore = True
    restored = await ask(
        sql.keyed,
        "rds",
        "RestoreDBInstanceFromDBSnapshot",
        DBInstanceIdentifier="db-dst",
        DBSnapshotIdentifier="db-snap-f",
    )
    assert restored.status == 200, restored.text("Message")
    await settled(sql, "db-dst")
    shown = await ask(sql.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier="db-dst")
    assert shown.text("DBInstanceStatus") == "failed"
    assert not any(call[0] == "volume_remove" for call in fake.calls)
