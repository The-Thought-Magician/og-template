"""ElastiCache snapshots and restores over the server's own routes, with the fake driver of the RDS
snapshot tests. A snapshot is SAVE in the cache, then a helper container that copies dump.rdb into
the backup volume; a cache made from a snapshot gets that file copied into its new data volume
before it starts. Nothing is run here: no Docker, no Valkey. Written, not run.
"""

from types import SimpleNamespace
from typing import Any, cast

import pytest

from app.cloud.call import Refused
from app.cloud.containers import ContainerDriver, ExecResult, JobResult
from app.cloud.sql import box, valkey_snaps

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the calls)
from .test_sql_amazon_snapshots_http import FakeDriver, fake  # noqa: F401  (the fake driver)

CACHE = {
    "CacheNodeType": "cache.t3.micro",
    "Engine": "valkey",
    "EngineVersion": "8.1",
    "NumCacheNodes": "1",
}


async def make_cache(sql_: SimpleNamespace, name: str, **extra: str) -> None:
    made = await ask(
        sql_.keyed, "elasticache", "CreateCacheCluster", CacheClusterId=name, **CACHE, **extra
    )
    assert made.status == 200, made.text("Message")
    # A describe moves a starting cache to available once its server answers PING.
    await ask(sql_.keyed, "elasticache", "DescribeCacheClusters", CacheClusterId=name)


async def make_snapshot(sql_: SimpleNamespace, source: str, name: str) -> Any:
    return await ask(
        sql_.keyed, "elasticache", "CreateSnapshot", CacheClusterId=source, SnapshotName=name
    )


def jobs(fake: FakeDriver) -> list[tuple[Any, ...]]:
    return [call for call in fake.calls if call[0] == "job"]


def volumes_of(fake: FakeDriver, *names: str) -> list[str]:
    return [
        call[1] for call in fake.calls if call[0] == "volume_create" and call[1].endswith(names)
    ]


async def test_a_cache_snapshot_is_saved_and_copied_into_the_backup_volume(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-cache-a")
    made = await make_snapshot(sql, "db-cache-a", "db-snap-a")
    assert made.status == 200, made.text("Message")
    assert any(call[0] == "execute" and "SAVE" in call for call in fake.calls)
    copy = [call for call in jobs(fake) if "cp" in call]
    assert len(copy) == 1
    # The copy reads the cache's data volume and writes the snapshot's own file in the backup
    # volume.
    mounts = dict(copy[0][2])
    assert "/data" in mounts.values() and "/backups" in mounts.values()
    assert copy[0][-2] == "/data/dump.rdb"
    assert copy[0][-1].startswith("/backups/snap-")


async def test_a_snapshot_over_the_room_is_refused_and_its_file_removed(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-cache-b")
    fake.size = str(10 * 1024**4)
    refused = await make_snapshot(sql, "db-cache-b", "db-snap-b")
    assert refused.status == 400
    assert refused.code() == "SnapshotQuotaExceeded"
    removals = [call for call in jobs(fake) if "rm" in call]
    assert len(removals) == 1 and removals[0][-1].startswith("/backups/snap-")


async def test_a_cache_that_does_not_save_refuses_the_snapshot(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-cache-c")
    fake.exit_code = 1
    refused = await make_snapshot(sql, "db-cache-c", "db-snap-c")
    assert refused.status == 400
    assert refused.code() == "InvalidCacheClusterState"
    assert jobs(fake) == []


async def test_a_cache_from_a_snapshot_gets_its_file_copied_in_before_it_starts(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    await make_cache(sql, "db-cache-d")
    await make_snapshot(sql, "db-cache-d", "db-snap-d")
    made = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheCluster",
        CacheClusterId="db-cache-e",
        SnapshotName="db-snap-d",
        **CACHE,
    )
    assert made.status == 200, made.text("Message")
    restore = [call for call in jobs(fake) if "cp" in call and call[-1] == "/data/dump.rdb"]
    assert len(restore) == 1
    assert restore[0][-2].startswith("/backups/snap-")
    # The copy ran before the cache's own container started.
    job_at = next(i for i, call in enumerate(fake.calls) if call[0] == "job" and "cp" in call)
    run_at = max(i for i, call in enumerate(fake.calls) if call[0] == "run")
    assert job_at < run_at


async def test_a_restore_from_a_missing_snapshot_is_not_found(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    missing = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheCluster",
        CacheClusterId="db-cache-f",
        SnapshotName="db-no-such",
        **CACHE,
    )
    assert missing.status == 404
    assert missing.code() == "SnapshotNotFoundFault"
    assert not [call for call in fake.calls if call[0] == "run"]


async def test_a_snapshot_delete_removes_its_file(sql: SimpleNamespace, fake: FakeDriver) -> None:
    await make_cache(sql, "db-cache-g")
    await make_snapshot(sql, "db-cache-g", "db-snap-g")
    deleted = await ask(sql.keyed, "elasticache", "DeleteSnapshot", SnapshotName="db-snap-g")
    assert deleted.status == 200, deleted.text("Message")
    removals = [call for call in jobs(fake) if "rm" in call]
    assert len(removals) == 1 and removals[0][-1].startswith("/backups/snap-")


async def test_a_password_is_never_a_word_of_the_cache_command(
    sql: SimpleNamespace, fake: FakeDriver
) -> None:
    made = await ask(
        sql.keyed,
        "elasticache",
        "CreateCacheCluster",
        CacheClusterId="db-cache-h",
        AuthToken="a-long-token-for-the-cache",
        **CACHE,
    )
    assert made.status == 200, made.text("Message")
    assert not any("a-long-token-for-the-cache" in str(call) for call in fake.calls)


# The helper functions are tested without the HTTP door: the driver's answers are the fake's.


class Answers:
    """A driver whose helper jobs and commands answer with the given codes and output."""

    settings = SimpleNamespace(cloud_run_containers=True)

    def __init__(self, exit_code: int = 0, output: str = "", timed_out: bool = False) -> None:
        self.exit_code = exit_code
        self.output = output
        self.timed_out = timed_out
        self.jobs: list[Any] = []

    async def run_job(self, spec: Any, timeout_s: int = 300) -> JobResult:
        self.jobs.append(spec)
        return JobResult(exit_code=self.exit_code, output=self.output, timed_out=self.timed_out)

    async def execute(
        self,
        ref: str,
        command: list[str],
        timeout_s: int = 60,
        *,
        env: dict[str, str] | None = None,
    ) -> ExecResult:
        return ExecResult(exit_code=self.exit_code, output=self.output)


def test_the_server_command_keeps_the_password_out_of_its_words() -> None:
    with_password = valkey_snaps.server_command(("--hz", "20"), password=True)
    assert "$VALKEY_PASSWORD" in with_password[2]
    assert "s3cret" not in " ".join(with_password)
    assert "--dir" in with_password and "/data" in with_password and "dump.rdb" in with_password
    assert valkey_snaps.server_command(("--hz", "20"), password=False)[0] == "valkey-server"


def test_the_password_goes_in_the_environment_only() -> None:
    env = valkey_snaps.password_env("a-token")
    assert env == {"VALKEY_PASSWORD": "a-token", "REDISCLI_AUTH": "a-token"}
    assert valkey_snaps.password_env(None) == {}
    assert valkey_snaps.password_env("") == {}


def test_a_snapshot_file_is_named_from_its_number_only() -> None:
    assert valkey_snaps.snap_file(7) == "snap-7.rdb"
    assert valkey_snaps.data_mb(10) == valkey_snaps.MIN_DATA_MB
    assert valkey_snaps.data_mb(1024) == 2048


async def test_a_save_that_does_not_answer_ok_is_refused() -> None:
    with pytest.raises(Refused):
        await valkey_snaps.save(box.Box(cast(ContainerDriver, Answers(output="ERR"))), "cid")


async def test_a_copy_past_the_cap_is_refused_and_the_file_removed() -> None:
    driver = Answers(output="100")
    with pytest.raises(Refused) as refused:
        await valkey_snaps.copy_out(
            box.Box(cast(ContainerDriver, driver)), "img", "data", "bk", "snap-1.rdb", 50, 0
        )
    assert refused.value.code == "SnapshotQuotaExceeded"
    assert driver.jobs[-1].command[0] == "rm"


async def test_a_copy_that_times_out_is_refused() -> None:
    with pytest.raises(Refused):
        await valkey_snaps.copy_in(
            box.Box(cast(ContainerDriver, Answers(timed_out=True))),
            "img",
            "data",
            "bk",
            "snap-1.rdb",
        )
