"""RDS and ElastiCache entry: a call that is not one of theirs is a programming error, a database
refusal of a value is the cloud's invalid-value answer, and any other failure is a 500 that names
only its type in the log. The database's own answers are stood in for by monkeypatching the one
call that runs the operation."""

import logging
from types import SimpleNamespace

import pytest
from sqlalchemy.exc import DataError

from app.cloud.sql import amazon
from app.cloud.sql.amazon import serve

from .test_sql_amazon_calls import ask, sql  # noqa: F401  (the fixtures of the RDS calls)


async def test_serve_is_only_for_rds_and_elasticache_calls() -> None:
    http = SimpleNamespace(
        scope={"raw_path": b"/", "query_string": b""},
        headers={"authorization": "AWS4-HMAC-SHA256 Credential=AKIA/20260101/us-east-1/sqs/aws4"},
    )
    with pytest.raises(ValueError, match="check claims first"):
        await serve(http, "rid", None, None)  # type: ignore[arg-type]


async def test_a_value_the_database_refuses_is_the_invalid_value_answer(
    sql: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refused(call: object, service: str) -> None:
        raise DataError("INSERT", {}, Exception("value too long"))

    monkeypatch.setattr(amazon, "answer", refused)
    reply = await ask(sql.keyed, "rds", "DescribeDBInstances")
    assert reply.status == 400
    assert reply.code() == "InvalidParameterValue"
    assert "holds a character that cannot be stored" in (reply.text("Message") or "")


async def test_an_unexpected_failure_is_a_500_that_logs_only_its_type(
    sql: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def broken(call: object, service: str) -> None:
        raise RuntimeError("the secret value 4242 is here")

    monkeypatch.setattr(amazon, "answer", broken)
    with caplog.at_level(logging.ERROR, logger="app.cloud"):
        reply = await ask(sql.keyed, "rds", "DescribeDBInstances")
    assert reply.status == 500
    assert reply.code() == "InternalFailure"
    logged = [
        record.getMessage() for record in caplog.records if "sql call failed" in record.message
    ]
    assert logged == ["sql call failed: RuntimeError"]
    assert "4242" not in "".join(logged)
