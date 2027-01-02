"""RDS snapshots over the server's own routes, on the test database, with a fake container driver.

A snapshot is a `pg_dump -Fc` file in the instance's backup volume; a restore runs `pg_restore` on a
new instance that mounts that volume. The fake driver records each call and answers `stat` with
the size given in `output`, so no Docker is touched. Written, not run.
"""

import asyncio
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any

import pytest

from app.cloud.containers.driver import ExecResult, JobResult, Started
from app.cloud.containers.errors import ContainerRefused
from app.cloud.sql import box, settings_sql_amazon

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)

INSTANCE = {
    "DBInstanceClass": "db.t3.micro",
    "Engine": "postgres",
    "AllocatedStorage": "20",
    "MasterUsername": "admin",
    "MasterUserPassword": "a-long-password",
}


class FakeDriver:
    """Answers like the container driver. `output` is what each command prints; `exit_code` is its
    exit code; `running` is what a container's state says."""

    settings = SimpleNamespace(cloud_run_containers=True)

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.output = "4096"
        # What `stat` of a helper's file prints: the file's size in bytes.
        self.size = "4096"
        self.exit_code = 0
        self.running = True
        # Set to refuse the next container run, or a pg_restore, with the driver's own sentence.
        self.refuse_run = False
        self.refuse_restore = False
        # The environment of each execute, so a password can be checked to be there and not in argv.
        self.env_calls: list[dict[str, str]] = []

    def named(self, word: str) -> list[tuple[Any, ...]]:
        return [call for call in self.calls if call[0] == "execute" and call[2] == word]

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.calls.append(("volume_create", name, size_mb))

    async def volume_remove(self, name: str) -> None:
        self.calls.append(("volume_remove", name))

    async def run(self, spec: Any) -> Started:
        if self.refuse_run:
            raise ContainerRefused("The memory would pass the total limit.")
        self.calls.append(("run", spec.name, spec.image, tuple(sorted(spec.mounts.items()))))
        return Started(id=f"cid-{spec.name}", name=spec.name, network="net", ports={})

    async def start(self, ref: str) -> None:
        self.calls.append(("start", ref))

    async def stop(self, ref: str, grace_s: int = 10) -> None:
        self.calls.append(("stop", ref))

    async def remove(self, ref: str) -> None:
        self.calls.append(("remove", ref))

    async def inspect(self, ref: str) -> dict[str, Any]:
        return {"State": {"Running": self.running}}

    async def execute(
        self,
        ref: str,
        command: list[str],
        timeout_s: int = 60,
        *,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        self.calls.append(("execute", ref, *command))
        self.env_calls.append(dict(env or {}))
        if self.refuse_restore and "pg_restore" in command:
            raise ContainerRefused("The command is refused by the driver.")
        # valkey-cli SAVE answers OK; every other command prints the fake's output.
        return ExecResult(
            exit_code=self.exit_code, output="OK" if "SAVE" in command else self.output
        )

    async def run_job(self, spec: Any, timeout_s: int = 300) -> JobResult:
        """A helper container: it runs to its end and its exit code is the fake's. `stat` prints the
        size."""
        self.calls.append(("job", spec.name, tuple(sorted(spec.mounts.items())), *spec.command))
        output = self.size if "stat" in spec.command else ""
        return JobResult(exit_code=self.exit_code, output=output, timed_out=False)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeDriver]:
    monkeypatch.setenv("CLOUD_SQL_ENABLED", "true")
    settings_sql_amazon.sql_settings.cache_clear()
    driver = FakeDriver()
    monkeypatch.setattr(box, "shared_driver", lambda: driver)
    yield driver
    settings_sql_amazon.sql_settings.cache_clear()


async def settled(sql_: SimpleNamespace, name: str) -> None:
    """Describes the instance, which moves a starting one to available when its engine answers."""
    await ask(sql_.keyed, "rds", "DescribeDBInstances", DBInstanceIdentifier=name)


async def make_instance(sql_: SimpleNamespace, name: str) -> None:
    made = await ask(sql_.keyed, "rds", "CreateDBInstance", DBInstanceIdentifier=name, **INSTANCE)
    assert made.status == 200, made.text("Message")
    await settled(sql_, name)


def backup_of(fake: FakeDriver) -> str:
    """The backup volume of the first instance made in a test: its name ends in -bk."""
    return next(
        call[1] for call in fake.calls if call[0] == "volume_create" and call[1].endswith("-bk")
    )


async def make_snapshot(sql_: SimpleNamespace, source: str, name: str) -> Any:
    return await ask(
        sql_.keyed,
        "rds",
        "CreateDBSnapshot",
        DBInstanceIdentifier=source,
        DBSnapshotIdentifier=name,
    )


async def test_a_snapshot_is_a_dump_written_into_the_backup_volume(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-one")
    made = await make_snapshot(sql, "db-one", "db-snap-1")
    assert made.status == 200, made.text("Message")
    dumps = fake.named("pg_dump")
    assert len(dumps) == 1
    argv = dumps[0][2:]
    assert "-Fc" in argv
    path = argv[argv.index("-f") + 1]
    assert path.startswith("/backups/snap-") and path.endswith(".dump")
    assert ("volume_create", backup_of(fake), 256) in fake.calls
    assert made.text("Status") == "available"
    assert made.text("SnapshotType") == "manual"


async def test_a_snapshot_over_the_room_is_refused_and_its_file_removed(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-two")
    fake.output = str(10 * 1024 * 1024 * 1024)
    refused = await make_snapshot(sql, "db-two", "db-snap-big")
    assert refused.status == 400
    assert refused.code() == "SnapshotQuotaExceeded"
    assert fake.named("rm"), "the file of a refused snapshot is removed"
    listed = await ask(sql.keyed, "rds", "DescribeDBSnapshots", DBSnapshotIdentifier="db-snap-big")
    assert listed.code() == "DBSnapshotNotFound"


async def test_a_failed_dump_refuses_the_snapshot(sql: SimpleNamespace, fake: FakeDriver) -> None:
    await make_instance(sql, "db-three")
    fake.exit_code = 1
    refused = await make_snapshot(sql, "db-three", "db-snap-bad")
    assert refused.status == 400
    assert refused.code() == "InvalidDBInstanceState"


async def test_a_snapshot_of_a_stopped_instance_is_refused(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-four")
    await ask(sql.keyed, "rds", "StopDBInstance", DBInstanceIdentifier="db-four")
    refused = await make_snapshot(sql, "db-four", "db-snap-4")
    assert refused.status == 400
    assert refused.code() == "InvalidDBInstanceState"


async def test_a_restore_mounts_the_source_backup_volume_and_runs_pg_restore(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-five")
    await make_snapshot(sql, "db-five", "db-snap-5")
    restored = await ask(
        sql.keyed,
        "rds",
        "RestoreDBInstanceFromDBSnapshot",
        DBInstanceIdentifier="db-six",
        DBSnapshotIdentifier="db-snap-5",
    )
    assert restored.status == 200, restored.text("Message")
    # The new container mounts the source's backup volume at /restore (volume -> path pairs).
    restoring = [
        call for call in fake.calls if call[0] == "run" and (backup_of(fake), "/restore") in call[3]
    ]
    assert len(restoring) == 1
    await settled(sql, "db-six")
    restores = fake.named("pg_restore")
    assert len(restores) == 1
    assert any(arg.startswith("/restore/snap-") for arg in restores[0])
    assert "--clean" in restores[0] and "--if-exists" in restores[0]


async def test_two_describes_of_a_restoring_instance_restore_it_once(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-seven")
    await make_snapshot(sql, "db-seven", "db-snap-7")
    await ask(
        sql.keyed,
        "rds",
        "RestoreDBInstanceFromDBSnapshot",
        DBInstanceIdentifier="db-eight",
        DBSnapshotIdentifier="db-snap-7",
    )
    await asyncio.gather(settled(sql, "db-eight"), settled(sql, "db-eight"))
    assert len(fake.named("pg_restore")) == 1


async def test_a_snapshot_delete_removes_its_file_and_keeps_the_volume_of_a_live_source(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-nine")
    await make_snapshot(sql, "db-nine", "db-snap-9")
    deleted = await ask(sql.keyed, "rds", "DeleteDBSnapshot", DBSnapshotIdentifier="db-snap-9")
    assert deleted.status == 200, deleted.text("Message")
    jobs = [
        call for call in fake.calls if call[0] == "job" and call[1].startswith("cloud-sql-job-")
    ]
    assert len(jobs) == 1
    assert jobs[0][-3:-1] == ("rm", "-f")
    assert jobs[0][-1].startswith("/backups/")
    # The source instance is still here, so its backup volume stays.
    assert ("volume_remove", backup_of(fake)) not in fake.calls


async def test_the_backup_volume_goes_with_the_last_snapshot_of_a_deleted_instance(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_instance(sql, "db-ten")
    await make_snapshot(sql, "db-ten", "db-snap-10")
    gone = await ask(
        sql.keyed,
        "rds",
        "DeleteDBInstance",
        DBInstanceIdentifier="db-ten",
        SkipFinalSnapshot="true",
    )
    assert gone.status == 200, gone.text("Message")
    # A snapshot is still in the backup volume, so the volume stays with the deleted instance.
    assert ("volume_remove", backup_of(fake)) not in fake.calls
    dropped = await ask(sql.keyed, "rds", "DeleteDBSnapshot", DBSnapshotIdentifier="db-snap-10")
    assert dropped.status == 200, dropped.text("Message")
    # The last snapshot is gone and its instance too, so the volume goes.
    assert fake.calls.count(("volume_remove", backup_of(fake))) == 1
