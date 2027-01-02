"""Tests for the faults fixed in the monitor by reading the code: the gRPC TLS pair, the answer of
the gRPC door to a database error, the alarm period, the channel prefix, the constant-time code
check, and the limits on list reads. No database and no cloud: the sessions are fakes, and the
statements are compiled to text to see their limits and prefixes."""

import asyncio
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Never, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.exc import DataError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import ClauseElement

from app.cloud import monitor
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.grpc import start as grpc_start
from app.cloud.monitor import alarms, amazon, amazon_alarms, google_alerts, google_config
from app.cloud.monitor.amazon_base import Ctx
from app.cloud.monitor.common import LIST_LIMIT, Problem
from app.config import Settings
from app.models import CloudAlarm, CloudMonitorItem

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
SETTINGS = cast(Settings, SimpleNamespace(cloud_push_local=False, cloud_topic_email=False))


def _text(statement: ClauseElement) -> str:
    return str(statement.compile(compile_kwargs={"literal_binds": True}))


# gRPC TLS: one of the pair without the other is refused, before any server is made.


def test_grpc_refuses_a_certificate_without_its_key() -> None:
    with pytest.raises(ValueError):
        asyncio.run(grpc_start(50051, [], cert="/nonexistent/cert.pem", key=None))


def test_grpc_refuses_a_key_without_its_certificate() -> None:
    with pytest.raises(ValueError):
        asyncio.run(grpc_start(50051, [], cert=None, key="/nonexistent/key.pem"))


def test_grpc_is_off_at_port_zero() -> None:
    assert (
        asyncio.run(grpc_start(0, [], cert="/nonexistent/cert.pem", key="/nonexistent/key.pem"))
        is None
    )


# The gRPC door answers a database error as the cloud's own refusal, not as a crash.


def test_call_json_turns_a_data_error_into_the_store_refusal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*args: object, **kwargs: object) -> Never:
        raise DataError("INSERT ...", None, Exception("a NUL character"))

    monkeypatch.setattr(monitor, "_run", fail)
    with pytest.raises(Refused) as refused:
        asyncio.run(
            monitor.call_json(
                "/",
                {"x-amz-target": "Logs_20140328.PutLogEvents"},
                {},
                request_id="req-1",
                sessions=cast(alarms.Sessions, None),
                settings=SETTINGS,
            )
        )
    assert refused.value.status == amazon.STORE.status


def test_call_json_hides_an_unexpected_error_and_logs_only_its_type(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def fail(*args: object, **kwargs: object) -> Never:
        raise RuntimeError("the secret value 12345")

    monkeypatch.setattr(monitor, "_run", fail)
    with pytest.raises(Refused) as refused:
        asyncio.run(
            monitor.call_json(
                "/",
                {"x-amz-target": "Logs_20140328.PutLogEvents"},
                {},
                request_id="req-1",
                sessions=cast(alarms.Sessions, None),
                settings=SETTINGS,
            )
        )
    assert refused.value.status == amazon.INTERNAL.status
    assert "12345" not in caplog.text
    assert "RuntimeError" in caplog.text


# An alarm's period must be a number of seconds; any other value is refused in plain words.


def test_make_refuses_a_period_that_is_not_a_number() -> None:
    with pytest.raises(Problem) as problem:
        asyncio.run(
            alarms.make(
                cast(AsyncSession, None),
                "amazon",
                "region",
                "alarm",
                settings_json={"period": "soon"},
                actions=[],
                server=SETTINGS,
                now=NOW,
            )
        )
    assert problem.value.kind == "invalid"


# A policy may send only to channels its key may use.


def test_policy_refuses_a_channel_outside_the_key_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(google_alerts, "_condition", lambda condition, name, index: condition)
    caller = cast(
        Caller,
        SimpleNamespace(
            monitor_prefix="projects/p/notificationChannels/mine",
            may_use_monitor=lambda name: name.startswith("projects/p/notificationChannels/mine"),
        ),
    )
    body = {
        "conditions": [{"conditionAbsent": {}}],
        "notificationChannels": ["projects/p/notificationChannels/other"],
    }
    with pytest.raises(Problem) as problem:
        asyncio.run(
            google_alerts._validated(
                cast(AsyncSession, SimpleNamespace()),
                caller,
                "projects/p",
                "projects/p/alertPolicies/1",
                body,
            )
        )
    assert problem.value.kind == "missing"


# The verification code is checked, and a right code verifies the channel.


def test_verify_accepts_the_right_code_and_refuses_the_wrong_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    channel = SimpleNamespace(
        scope="projects/p",
        name="projects/p/notificationChannels/c",
        settings={"verificationStatus": "UNVERIFIED"},
    )

    async def fake_channel(session: object, caller: object, name: str) -> object:
        return channel

    async def fake_find(session: object, kind: str, scope: str, name: str) -> object:
        expires = (NOW + timedelta(minutes=5)).isoformat()
        return SimpleNamespace(id=1, settings={"code": "123456", "expires": expires})

    async def fake_count(call: object, code_id: int) -> int:
        return 1

    monkeypatch.setattr(google_alerts, "_count_wrong", fake_count)

    monkeypatch.setattr(google_alerts, "_channel", fake_channel)
    monkeypatch.setattr(google_alerts, "find", fake_find)
    session = SimpleNamespace(flush=AsyncMock(), delete=AsyncMock())
    call = cast(Call, SimpleNamespace(session=session, now=NOW))
    caller = cast(Caller, SimpleNamespace())

    wrong = google_alerts.verify(
        call, caller, "projects/p/notificationChannels/c", {"code": "000000"}
    )
    with pytest.raises(Problem) as problem:
        asyncio.run(wrong)
    assert problem.value.kind == "invalid"

    right = google_alerts.verify(
        call, caller, "projects/p/notificationChannels/c", {"code": "123456"}
    )
    assert asyncio.run(right)["verificationStatus"] == "VERIFIED"


# List reads are bounded, and a key's prefix is applied in the query itself.


def test_within_keeps_the_prefix_in_the_query_and_sets_the_limit() -> None:
    caller = cast(Caller, SimpleNamespace(monitor_prefix="projects/p/"))
    statement = google_config.within(select(CloudMonitorItem), caller, CloudMonitorItem.name)
    text = _text(statement)
    assert "LIKE" in text
    assert f"LIMIT {LIST_LIMIT}" in text


def test_within_reads_nothing_for_a_key_without_a_prefix() -> None:
    caller = cast(Caller, SimpleNamespace(monitor_prefix=None))
    text = _text(google_config.within(select(CloudMonitorItem), caller, CloudMonitorItem.name))
    assert "LIKE" not in text


def test_amazon_describe_reads_nothing_without_a_prefix() -> None:
    session = SimpleNamespace(execute=AsyncMock())
    ctx = cast(
        Ctx,
        SimpleNamespace(
            caller=SimpleNamespace(monitor_prefix=None, may_use_monitor=lambda name: False),
            session=session,
        ),
    )
    found = asyncio.run(amazon_alarms._own_alarms(ctx, select(CloudAlarm)))
    assert found == []
    session.execute.assert_not_awaited()


def test_amazon_describe_applies_the_prefix_and_the_limit_in_the_query() -> None:
    result = SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: ["alarm-a"]))
    session = SimpleNamespace(execute=AsyncMock(return_value=result))
    ctx = cast(
        Ctx,
        SimpleNamespace(
            caller=SimpleNamespace(monitor_prefix="team-", may_use_monitor=lambda name: True),
            session=session,
        ),
    )
    found = asyncio.run(amazon_alarms._own_alarms(ctx, select(CloudAlarm), prefix="team-a"))
    assert found == ["alarm-a"]
    text = _text(session.execute.await_args.args[0])
    assert "LIKE" in text
    assert f"LIMIT {amazon_alarms.DESCRIBE_LIMIT}" in text


# The Entra scopes list the five monitor audiences, each one the audience its API checks.


def test_azure_scopes_list_each_monitor_audience() -> None:
    from app.cloud import auth
    from app.cloud.monitor import azure_auth

    issued = {value.rstrip("/") for value in auth.AZURE_AUDIENCES.values()}
    for audience in azure_auth.AUDIENCES.values():
        assert audience.rstrip("/") in issued
