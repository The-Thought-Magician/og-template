"""RDS containers over the server's own routes, with a fake container driver: an instance whose
container has stopped is failed, an engine that does not answer keeps it starting, a password the
container will not take is refused, and a delete removes the container and both volumes, also
when the container was never made again. A snapshot file that is not there needs no volume."""

from types import SimpleNamespace
from typing import cast

import pytest

from app.cloud.call import Refused
from app.cloud.sql import amazon_runs, box
from app.cloud.sql.amazon_common import Ask
from app.cloud.sql.tables_sql_amazon import CloudSqlInstance, CloudSqlSnapshot

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)
from .test_sql_amazon_snapshots_http import (  # noqa: F401  (the fake driver and its fixture)
    INSTANCE,
    FakeDriver,
    fake,
    make_instance,
)


async def create_only(sql_: SimpleNamespace, name: str) -> None:
    made = await ask(sql_.keyed, "rds", "CreateDBInstance", DBInstanceIdentifier=name, **INSTANCE)
    assert made.status == 200, made.text("Message")


async def test_an_instance_whose_container_stopped_is_failed_when_described(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await create_only(sql, "db-dead")
    fake.running = False
    reply = await ask(sql.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier="db-dead")
    assert reply.status == 200
    assert reply.text("DBInstanceStatus") == "failed"


async def test_an_engine_that_does_not_answer_keeps_the_instance_starting(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await create_only(sql, "db-slow")
    fake.exit_code = 1
    waiting = await ask(sql.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier="db-slow")
    assert waiting.text("DBInstanceStatus") == "creating"
    fake.exit_code = 0
    ready = await ask(sql.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier="db-slow")
    assert ready.text("DBInstanceStatus") == "available"


async def test_a_master_password_the_container_will_not_take_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-pw")
    fake.exit_code = 1
    reply = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-pw",
        MasterUserPassword="another-long-one",
    )
    assert reply.status == 400
    assert reply.code() == "InvalidDBInstanceState"
    assert "could not be set" in (reply.text("Message") or "")


async def test_a_delete_removes_the_container_and_both_volumes(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-gone")
    reply = await ask(
        sql.keyed,
        "rds",
        "DeleteDBInstance",
        DBInstanceIdentifier="db-gone",
        SkipFinalSnapshot="true",
    )
    assert reply.status == 200
    kinds = [call[0] for call in fake.calls]
    assert "remove" in kinds
    removed = [call[1] for call in fake.calls if call[0] == "volume_remove"]
    assert len(removed) == 2
    assert removed[1].endswith("-bk")


async def test_a_delete_of_an_instance_whose_container_was_not_made_again_removes_its_volumes(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-unmade")
    fake.refuse_run = True
    changed = await ask(
        sql.keyed,
        "rds",
        "ModifyDBInstance",
        DBInstanceIdentifier="db-unmade",
        DBInstanceClass="db.t3.small",
    )
    assert changed.status == 200
    assert changed.text("DBInstanceStatus") == "failed"
    fake.refuse_run = False
    calls_before = len(fake.calls)
    deleted = await ask(
        sql.keyed,
        "rds",
        "DeleteDBInstance",
        DBInstanceIdentifier="db-unmade",
        SkipFinalSnapshot="true",
    )
    assert deleted.status == 200
    later = [call[0] for call in fake.calls[calls_before:]]
    assert "remove" not in later
    assert later.count("volume_remove") == 2


async def test_a_snapshot_with_no_volume_has_no_file_to_drop() -> None:
    snap = SimpleNamespace(volume=None, file="snap-1.dump", kind="rds", engine="postgres")
    await amazon_runs.drop_dump(cast(Ask, None), cast(CloudSqlSnapshot, snap))


async def test_starting_an_instance_with_no_container_is_refused_before_any_command() -> None:
    driver = FakeDriver()
    row = SimpleNamespace(container_id=None, status="stopped")
    with pytest.raises(Refused) as refused:
        await amazon_runs.start(
            cast(Ask, None), cast(CloudSqlInstance, row), driver=cast(box.Box, driver)
        )
    assert refused.value.code == "InvalidDBInstanceState"
    assert driver.calls == []


async def test_removing_an_instance_with_no_container_or_volume_calls_no_driver() -> None:
    driver = FakeDriver()
    row = SimpleNamespace(container_id=None, volume=None)
    await amazon_runs.remove(
        cast(Ask, None), cast(CloudSqlInstance, row), driver=cast(box.Box, driver)
    )
    assert driver.calls == []
