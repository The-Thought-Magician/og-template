"""RDS and ElastiCache: the faults found in review, one test each. No database, no container and no
network: a fake session records the statements, and a fake driver records the volume calls.
Written, not run; the main session runs them once."""

import asyncio
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.cloud.call import Refused
from app.cloud.sql import (
    amazon,
    amazon_cache,
    amazon_cache_snaps,
    amazon_groups,
    amazon_rds_snaps,
    amazon_tags,
)
from app.cloud.sql import amazon_runs as runs
from app.cloud.sql.amazon_common import Ask
from app.cloud.sql.amazon_query import Params
from app.cloud.sql.amazon_xml import Many

RDS_SCOPE = (
    "AWS4-HMAC-SHA256 Credential=AKIA0000/20260101/us-east-1/rds/aws4_request, "
    "SignedHeaders=host, Signature=00"
)
ARN = "arn:aws:rds:us-east-1:000000000000:db:app-one"
SETTINGS = SimpleNamespace(cloud_region="us-east-1", cloud_account_id="000000000000")


class FakeSession:
    """Records each statement and each call in order. `scalar` answers with `row`."""

    def __init__(self, row: Any = None) -> None:
        self.row = row
        self.statements: list[Any] = []
        self.order: list[str] = []

    async def scalar(self, statement: Any) -> Any:
        self.statements.append(statement)
        self.order.append("scalar")
        return self.row

    async def execute(self, statement: Any, params: Any = None) -> None:
        self.order.append("execute")

    async def flush(self) -> None:
        self.order.append("flush")


def ask_with(params: dict[str, str], kind: str = "rds") -> Ask:
    caller = SimpleNamespace(sql_prefix="")
    return Ask(call=None, caller=caller, params=Params(params), kind=kind)  # type: ignore[arg-type]


def compiled(statement: Any) -> str:
    return str(statement.compile(dialect=postgresql.dialect()))


def tag_flat(count: int) -> dict[str, str]:
    flat: dict[str, str] = {}
    for index in range(1, count + 1):
        flat[f"Tags.Tag.{index}.Key"] = f"key-{index}"
        flat[f"Tags.Tag.{index}.Value"] = "value"
    return flat


def versions(params: dict[str, str]) -> list[str]:
    result = asyncio.run(amazon_groups.engine_versions(ask_with(params), "rds"))
    many: Many = result["DBEngineVersions"]
    return [item["EngineVersion"] for item in many.items]


def test_tags_over_the_limit_are_refused_and_the_limit_is_kept() -> None:
    assert len(Params(tag_flat(50)).tags()) == 50
    with pytest.raises(Refused) as refused:
        Params(tag_flat(51)).tags()
    assert refused.value.code == "TagQuotaPerResourceExceeded"


def test_engine_versions_refuses_filters() -> None:
    with pytest.raises(Refused) as refused:
        versions({"Filters": "x"})
    assert refused.value.code == "UnsupportedOperation"


def test_engine_versions_honours_default_only_and_family() -> None:
    assert versions({"DefaultOnly": "true"}) == ["17"]
    assert versions({"DBParameterGroupFamily": "postgres16"}) == ["16"]
    assert versions({}) == ["16", "17"]


def test_describe_parameters_refuses_filters_before_reading_the_group() -> None:
    ask = ask_with({"DBParameterGroupName": "g", "Filters": "x"})
    with pytest.raises(Refused) as refused:
        asyncio.run(amazon_groups.describe_parameters(ask, "rds"))
    assert refused.value.code == "UnsupportedOperation"


@pytest.mark.parametrize("name", ["IncludeShared", "IncludePublic", "DbiResourceId"])
def test_describe_snapshots_refuses_sharing_flags(name: str) -> None:
    with pytest.raises(Refused) as refused:
        asyncio.run(amazon_rds_snaps.describe_db_snapshots(ask_with({name: "true"})))
    assert refused.value.code == "UnsupportedOperation"


def test_cache_snapshot_refuses_a_kms_key() -> None:
    ask = ask_with({"KmsKeyId": "k", "CacheClusterId": "c"}, kind="elasticache")
    with pytest.raises(Refused) as refused:
        asyncio.run(amazon_cache_snaps.create_snapshot(ask))
    assert refused.value.code == "UnsupportedOperation"
    assert "KmsKeyId" in refused.value.message


def test_cache_describe_refuses_false_node_info() -> None:
    ask = ask_with({"ShowCacheNodeInfo": "false"}, kind="elasticache")
    with pytest.raises(Refused) as refused:
        asyncio.run(amazon_cache.describe_cache_clusters(ask))
    assert refused.value.code == "UnsupportedOperation"


class _Begin:
    async def __aenter__(self) -> object:
        return object()

    async def __aexit__(self, *exc: object) -> bool:
        return False


class _Sessions:
    def begin(self) -> _Begin:
        return _Begin()


class _Http:
    method = "POST"
    scope = {"raw_path": b"/", "query_string": b""}
    headers = {"authorization": RDS_SCOPE}

    async def stream(self) -> AsyncIterator[bytes]:
        yield b"Action=CreateDBInstance&Version=2014-10-31"


def test_a_name_taken_by_two_writers_at_once_is_a_refusal_not_a_500(monkeypatch: Any) -> None:
    async def clash(call: Any, service: str) -> None:
        raise IntegrityError("INSERT", {}, Exception("duplicate key"))

    monkeypatch.setattr(amazon, "answer", clash)
    response = asyncio.run(amazon.serve(_Http(), "rid", _Sessions(), SimpleNamespace()))  # type: ignore[arg-type]
    assert response.status_code == 400
    assert b"InvalidParameterCombination" in response.body


def _volume_row() -> SimpleNamespace:
    return SimpleNamespace(
        id=7,
        kind="rds",
        engine="postgres",
        engine_version="17",
        instance_class="db.t3.micro",
        storage_gb=20,
        master_user="app",
        db_name=None,
        secret=None,
        parameters={},
        port=26000,
        volume=None,
        pending_restore=None,
        status="creating",
        container_id=None,
    )


class _FailingDriver:
    """Makes volumes, then fails the start with an error that is not a refusal."""

    def __init__(self) -> None:
        self.created: list[str] = []
        self.removed: list[str] = []

    async def volume_create(self, name: str, size_mb: int) -> None:
        self.created.append(name)

    async def volume_remove(self, name: str) -> None:
        self.removed.append(name)

    async def run(self, spec: Any) -> None:
        raise RuntimeError("the socket dropped")


def test_launch_removes_its_volumes_on_any_failure() -> None:
    driver = _FailingDriver()
    ask = SimpleNamespace(session=FakeSession(), sql=SimpleNamespace(cloud_sql_snapshot_max_mb=256))
    with pytest.raises(RuntimeError):
        asyncio.run(runs.launch(ask, _volume_row(), driver))  # type: ignore[arg-type]
    assert len(driver.created) == 2
    assert driver.removed == driver.created


class _Reply:
    exit_code = 0
    output = ""


class _RunningDriver:
    async def running(self, ref: str) -> bool:
        return True

    async def execute(self, ref: str, argv: list[str], **kwargs: Any) -> _Reply:
        return _Reply()


def test_reconcile_fails_a_restore_whose_snapshot_is_gone(monkeypatch: Any) -> None:
    monkeypatch.setattr(runs, "_driver", lambda ask: _RunningDriver())
    row = _volume_row()
    row.status = "starting"
    row.container_id = "c1"
    row.pending_restore = "snap-gone"
    ask = SimpleNamespace(session=FakeSession(row=None))
    asyncio.run(runs.reconcile(ask, row))  # type: ignore[arg-type]
    assert row.status == "failed"


def test_backup_cap_is_read_under_a_lock_taken_first() -> None:
    session = FakeSession(row=0)
    ask = SimpleNamespace(session=session)
    total = asyncio.run(runs._used_bytes(ask, "cloud-sql-rds-7-data-bk"))  # type: ignore[arg-type]
    assert total == 0
    assert session.order == ["execute", "scalar"]


def test_tag_writers_lock_the_row() -> None:
    session = FakeSession(row=SimpleNamespace(tags={}))
    ask = SimpleNamespace(
        session=session,
        settings=SETTINGS,
        kind="rds",
        caller=SimpleNamespace(sql_prefix=""),
    )
    asyncio.run(amazon_tags._resource(ask, ARN, lock=True))  # type: ignore[arg-type]
    assert "FOR UPDATE" in compiled(session.statements[-1])
    asyncio.run(amazon_tags._resource(ask, ARN))  # type: ignore[arg-type]
    assert "FOR UPDATE" not in compiled(session.statements[-1])


def test_group_writers_lock_the_row() -> None:
    session = FakeSession(row=SimpleNamespace(name="g1"))
    ask = SimpleNamespace(session=session, caller=SimpleNamespace(sql_prefix=""))
    names = amazon_groups.NAMES["rds"]
    asyncio.run(amazon_groups._group(ask, names, "g1", lock=True))  # type: ignore[arg-type]
    assert "FOR UPDATE" in compiled(session.statements[-1])


def test_snapshot_delete_locks_and_cache_restore_shares() -> None:
    session = FakeSession(row=SimpleNamespace(name="s1", engine_version="8.1"))
    ask = SimpleNamespace(session=session, caller=SimpleNamespace(sql_prefix=""))
    asyncio.run(amazon_cache_snaps._snapshot(ask, "s1", lock=True))  # type: ignore[arg-type]
    assert "FOR UPDATE" in compiled(session.statements[-1])
    asyncio.run(amazon_cache._restore_source(ask, "s1", "8.1"))  # type: ignore[arg-type]
    assert "FOR SHARE" in compiled(session.statements[-1])
