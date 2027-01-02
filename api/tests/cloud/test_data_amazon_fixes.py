"""DynamoDB fixes found by review: one test for each fault, with no database and no server. Each
case builds its own table, item and call, and a fake session where a statement must be seen."""

import gzip
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.data import amazon as dynamo
from app.cloud.data import amazon_backup as backup
from app.cloud.data import amazon_common as common
from app.cloud.data import amazon_control as control
from app.cloud.data import amazon_expr as expr
from app.cloud.data import amazon_files as files
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_legacy as legacy
from app.cloud.data import amazon_partiql as partiql
from app.cloud.data import amazon_read as read
from app.cloud.data import amazon_store as store
from app.cloud.data import amazon_streams as streams
from app.cloud.data import amazon_sweep as sweep
from app.cloud.data import amazon_tables as tables
from app.cloud.data.amazon_common import Ask
from app.cloud.data.settings_amazon import dynamo_settings
from app.cloud.data.tables_amazon import DynamoExport, DynamoStream, DynamoTable

NOW = datetime(1970, 1, 1, 0, 1, 40, tzinfo=UTC)
FAKE_ACCOUNT = "000000000000"


def hash_table(name: str = "t", kind: str = "S", attribute: str = "pk") -> DynamoTable:
    return DynamoTable(
        name=name,
        table_id="tid",
        status="ACTIVE",
        created_at=NOW,
        key_schema=[{"AttributeName": attribute, "KeyType": "HASH"}],
        attribute_definitions=[{"AttributeName": attribute, "AttributeType": kind}],
        billing_mode="PAY_PER_REQUEST",
        provisioned={},
        on_demand=None,
        warm=None,
        table_class="STANDARD",
        sse=None,
        deletion_protection=False,
        stream_label=None,
        policy=None,
        policy_revision=None,
        tags={},
        pitr_enabled=False,
        ttl_attribute=None,
        ttl_enabled=False,
        id=1,
    )


def call_of(session: Any = None, params: dict[str, Any] | None = None) -> Ask:
    settings = SimpleNamespace(cloud_region="eu-test-1", cloud_account_id=FAKE_ACCOUNT)
    fake = SimpleNamespace(session=session, settings=settings, now=NOW)
    # The stand-ins hold only what these paths read: the call's session and settings, no key.
    return Ask(call=cast(Call, fake), caller=cast(Caller, None), params=params or {})


class FakeResult:
    def scalars(self) -> Any:
        return iter([])


class FakeSession:
    """Records each statement it is given, and answers an empty result."""

    def __init__(self) -> None:
        self.statements: list[Any] = []

    async def execute(self, statement: Any) -> FakeResult:
        self.statements.append(statement)
        return FakeResult()

    async def flush(self) -> None:
        return None


def code_of(work: Any) -> str:
    with pytest.raises(Refused) as caught:
        work()
    return caught.value.code


async def code_async(work: Any) -> str:
    with pytest.raises(Refused) as caught:
        await work
    return caught.value.code


# partiql: an INSERT of a value that is not a struct used to raise KeyError; it is refused now.
async def test_insert_of_a_non_struct_is_refused() -> None:
    statement = partiql.parse("INSERT INTO t VALUE ?", [{"S": "x"}])
    assert (
        await code_async(partiql._insert(call_of(), hash_table(), statement))
        == "ValidationException"
    )


# partiql: an UPDATE that sets or removes a key attribute would leave the row's key columns wrong.
async def test_update_of_a_key_attribute_is_refused() -> None:
    statement = partiql.parse("UPDATE t SET pk = 'y' WHERE pk = 'x'", [])
    assert (
        await code_async(partiql._update(call_of(), hash_table(), statement))
        == "ValidationException"
    )
    removal = partiql.parse("UPDATE t SET other = 'y' REMOVE pk WHERE pk = 'x'", [])
    assert (
        await code_async(partiql._update(call_of(), hash_table(), removal)) == "ValidationException"
    )


# partiql: nesting past the depth limit is refused, not left to the recursion limit.
def test_deeply_nested_statement_is_refused() -> None:
    text = "INSERT INTO t VALUE " + "[" * 40 + "]" * 40
    assert code_of(lambda: partiql.parse(text, [])) == "ValidationException"


def test_shallow_nesting_still_parses() -> None:
    text = "INSERT INTO t VALUE " + "[" * 5 + "]" * 5
    assert partiql.parse(text, []).kind == "INSERT"


# read: a key condition whose value names no value (a missing or an attribute operand) is refused.
def test_key_condition_with_no_key_value_is_refused() -> None:
    table = hash_table()
    node = ("cmp", "=", ("path", (("name", "pk"),)), ("path", (("name", "other"),)))
    target = read.Target(table, None)
    assert (
        code_of(lambda: read.key_condition(node, target, expr.Names(), {"pk": "S"}))
        == "ValidationException"
    )


# read: a page loads at most MAX_PAGE_ROWS rows, whatever Limit asks.
async def test_page_loads_a_bounded_number_of_rows() -> None:
    session = FakeSession()
    target = read.Target(hash_table(), None)
    await read.page(call_of(session), target, [], ["hk", "rk_key"], None, True, 2_000_000_000)
    sql = str(
        session.statements[0].compile(
            dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert f"LIMIT {read.MAX_PAGE_ROWS}" in sql


# legacy: a BETWEEN with other than two values is refused, whichever form gives it.
def test_between_needs_exactly_two_values() -> None:
    scan = {
        "ScanFilter": {"a": {"ComparisonOperator": "BETWEEN", "AttributeValueList": [{"N": "1"}]}}
    }
    assert code_of(lambda: legacy.scan_filter(scan)) == "ValidationException"
    query = {
        "KeyConditions": {"a": {"ComparisonOperator": "BETWEEN", "AttributeValueList": [1, 2, 3]}}
    }
    assert code_of(lambda: legacy.key_conditions(query)) == "ValidationException"


# common: a time that is NaN, infinite, huge, a text or a bool is refused; a real one is read.
@pytest.mark.parametrize("value", [float("nan"), float("inf"), -1.0, 1e30, "1", True, None])
def test_epoch_time_refuses_bad_values(value: object) -> None:
    assert code_of(lambda: common.epoch_time(value)) == "ValidationException"


def test_epoch_time_reads_a_real_time() -> None:
    assert common.epoch_time(100) == NOW


# streams: the sequence number takes ASCII digits; other digits that int() refuses are refused.
def test_sequence_number_takes_ascii_digits_only() -> None:
    assert streams.SEQUENCE.fullmatch("0123") is not None
    assert streams.SEQUENCE.fullmatch("\u00b2") is None


async def test_sequence_number_with_other_digits_is_refused() -> None:
    params = {"SequenceNumber": "\u00b2"}
    work = streams._position(call_of(params=params), cast(DynamoStream, None), "AT_SEQUENCE_NUMBER")
    assert await code_async(work) == "ValidationException"


async def test_at_timestamp_nan_is_refused() -> None:
    work = streams._position(
        call_of(params={"Timestamp": float("nan")}), cast(DynamoStream, None), "AT_TIMESTAMP"
    )
    assert await code_async(work) == "ValidationException"


# backup: a restore override that is not built is refused; a capacity must be a whole number.
def test_restore_override_not_built_is_refused() -> None:
    params = {"GlobalSecondaryIndexOverride": [{"IndexName": "i"}]}
    assert code_of(lambda: backup._override({}, params)) == "ValidationException"


@pytest.mark.parametrize("value", ["x", None, 0, -3, 1.5, True])
def test_restore_capacity_must_be_a_whole_number(value: object) -> None:
    params = {"ProvisionedThroughputOverride": {"ReadCapacityUnits": value}}
    assert code_of(lambda: backup._override({}, params)) == "ValidationException"


def test_restore_capacity_is_kept_when_valid() -> None:
    params = {"ProvisionedThroughputOverride": {"ReadCapacityUnits": 5, "WriteCapacityUnits": 2}}
    out = backup._override({}, params)
    assert out["provisioned"] == {"ReadCapacityUnits": 5, "WriteCapacityUnits": 2}


# files: one long line of an import file is read only up to the byte limit, then refused.
def test_import_file_long_line_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "long.json.gz"
    with gzip.open(path, "wb") as out:
        out.write(b"x" * 5000 + b"\n")
    assert code_of(lambda: files._read(path, "GZIP", 1000)) == "LimitExceededException"


def test_import_file_small_lines_are_read(tmp_path: Path) -> None:
    path = tmp_path / "small.json"
    path.write_bytes(b'{"Item": {"a": {"S": "1"}}}\n\n{"Item": {"a": {"S": "2"}}}\n')
    assert len(files._read(path, "NONE", 10_000)) == 2


# files: two items of one key are refused, even when their numbers are written differently.
def test_import_refuses_one_key_written_two_ways() -> None:
    table = hash_table(kind="N", attribute="id")
    seen: set[tuple[str, str]] = set()
    files._once(seen, keys.parts_from_item(table, {"id": {"N": "1"}}))
    again = keys.parts_from_item(table, {"id": {"N": "1.0"}})
    assert code_of(lambda: files._once(seen, again)) == "ValidationException"


# files: an import's options that are not built are refused before anything is read.
async def test_import_refuses_input_format_options() -> None:
    params = {"InputFormatOptions": {"Csv": {"Delimiter": ","}}}
    assert await code_async(files.import_table(call_of(params=params))) == "ValidationException"


async def test_import_refuses_bucket_owner() -> None:
    params = {"S3BucketSource": {"S3Bucket": "bucket-a", "S3BucketOwner": "1"}}
    assert await code_async(files.import_table(call_of(params=params))) == "ValidationException"


# files: an export's shape has no ProcessedItemCount, and a summary says its type.
def test_export_shape_matches_dynamodb() -> None:
    row = SimpleNamespace(
        arn="arn-x",
        status="COMPLETED",
        table_arn="tarn",
        bucket="b",
        prefix="",
        manifest_key="m",
        started_at=NOW,
        ended_at=NOW,
        item_count=1,
        size_bytes=2,
        export_time=None,
        client_token=None,
    )
    assert "ProcessedItemCount" not in files._export_body(cast(DynamoExport, row))
    assert files._export_summary(row) == {
        "ExportArn": "arn-x",
        "ExportStatus": "COMPLETED",
        "ExportType": "FULL_EXPORT",
    }


# tables: a table description has no ResourcePolicy member; the policy is read by its own call.
async def test_table_description_has_no_resource_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    async def no_counts(session: Any, table_id: int) -> tuple[int, int]:
        return 0, 0

    monkeypatch.setattr(tables, "_counts", no_counts)
    table = hash_table()
    table.policy = "{}"
    description = await tables.describe(call_of(FakeSession()), table)
    assert "ResourcePolicy" not in description
    assert description["TableName"] == "t"


# tables: a backfill of more items than the limit is refused before the items are read.
@pytest.fixture
def small_item_cap(monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("DYNAMO_FILE_MAX_ITEMS", "5")
    dynamo_settings.cache_clear()
    yield
    dynamo_settings.cache_clear()


def test_backfill_refuses_too_many_items(small_item_cap: Any) -> None:
    tables._backfill_fits(5)
    assert code_of(lambda: tables._backfill_fits(6)) == "LimitExceededException"


# tables and backups: a table creation takes the one creation lock before it checks the name.
async def test_table_creation_takes_the_creation_lock() -> None:
    session = FakeSession()
    await common.lock_table_creates(cast(AsyncSession, session))
    assert "pg_advisory_xact_lock" in str(session.statements[0])


# control: a change to tags or a policy locks the table; a read does not.
async def test_tag_change_locks_the_table(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[bool] = []

    async def table_named(ask: Ask, given: str, *, lock: bool = False) -> SimpleNamespace:
        seen.append(lock)
        return SimpleNamespace(tags={}, policy=None, policy_revision=None)

    monkeypatch.setattr(control, "table_named", table_named)
    params = {"ResourceArn": "tbl", "Tags": [{"Key": "k", "Value": "v"}]}
    await control.tag_resource(call_of(FakeSession(), params))
    await control.list_tags_of_resource(call_of(FakeSession(), {"ResourceArn": "tbl"}))
    assert seen == [True, False]


# control: CancelBulkOperation has its own handler, which checks its arn and finds nothing.
def test_cancel_bulk_is_its_own_operation() -> None:
    assert dynamo.OPERATIONS["CancelBulkOperation"] is control.cancel_bulk


async def test_cancel_bulk_checks_its_arn() -> None:
    assert await code_async(control.cancel_bulk(call_of(params={}))) == "ValidationException"
    params = {"BulkOperationArn": "x" * 37}
    assert (
        await code_async(control.cancel_bulk(call_of(params=params))) == "ResourceNotFoundException"
    )


# store: a locked read takes the committed row, not a copy this session read earlier.
def test_locked_row_refreshes_the_session_copy() -> None:
    parts = keys.parts_from_item(hash_table(), {"pk": {"S": "a"}})
    statement = store.locked_row(1, parts)
    assert statement._execution_options.get("populate_existing") is True


# sweep: an item whose TTL moved into the future is not deleted once it is locked.
def test_ttl_is_checked_on_the_locked_item() -> None:
    assert sweep.ttl_due({"ttl": {"N": "100"}}, "ttl", NOW) is True
    assert sweep.ttl_due({"ttl": {"N": "101"}}, "ttl", NOW) is False
    assert sweep.ttl_due({"ttl": {"S": "1"}}, "ttl", NOW) is False
    assert sweep.ttl_due({}, "ttl", NOW) is False
    assert sweep.ttl_due({"ttl": {"N": "1"}}, None, NOW) is False
