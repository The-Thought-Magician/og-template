"""Oracle's monitor on the database: log groups and logs, ingestion and search, metrics and their
summary, an alarm that fires and is seen, and a suppression that keeps its state. The handlers are
called directly, with a key that may use every name. No cloud is called, and the background loop is
not started."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import config
from app.cloud.auth import Caller
from app.cloud.call import Call, Request
from app.cloud.monitor import (
    alarms,
    oracle_alarms,
    oracle_ingest,
    oracle_logs,
    oracle_metrics,
    oracle_search,
    oracle_suppress,
)
from app.cloud.monitor.common import Problem
from app.cloud.server import create_app
from app.cloud.topics.oracle_shape import Req
from app.models import CloudTopic
from tests.reset import empty_tables

Sessions = async_sessionmaker[AsyncSession]
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
TENANCY = "ocid1.tenancy.oc1..t"
COMPARTMENT = "ocid1.compartment.oc1..c"
TOPIC = "ocid1.onstopic.oc1..topic"
ENTRY = "6f3c1c0e-3f7e-4b7e-9d2a-1f0e9a6b2c11"


class EveryName(Caller):
    """A key that may use every name, as a key made with empty name prefixes may."""

    def __init__(self) -> None:
        super().__init__(f"{TENANCY}/user/fingerprint", "", "", "oracle", monitor_prefix="")


@pytest.fixture
async def sessions(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Sessions]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
    yield app.state.sessions


def req_of(
    session: AsyncSession,
    settings: config.Settings,
    *,
    args: dict[str, str] | None = None,
    query: dict[str, str] | None = None,
    body: dict[str, Any] | None = None,
) -> Req:
    request = Request(
        method="POST", raw_path="/x", query="", headers={}, body=b"", request_id="test"
    )
    call = Call(request, session, settings, NOW)
    return Req(call, EveryName(), args or {}, query or {}, body or {})


def metric_body(value: float) -> dict[str, Any]:
    stream = {
        "namespace": "app_stats",
        "name": "cpu",
        "compartmentId": COMPARTMENT,
        "dimensions": {"host": "h1"},
        "datapoints": [{"timestamp": "2027-01-01T11:59:30Z", "value": value}],
    }
    return {"metricData": [stream], "batchAtomicity": "NON_ATOMIC"}


async def make_alarm(sessions: Sessions, settings: config.Settings) -> dict[str, Any]:
    async with sessions.begin() as session:
        session.add(
            CloudTopic(cloud="oracle", scope=TENANCY, name="pages", settings={"ocid": TOPIC})
        )
    async with sessions.begin() as session:
        await oracle_metrics.post_data(req_of(session, settings, body=metric_body(5)))
    body = {
        "displayName": "hot",
        "compartmentId": COMPARTMENT,
        "metricCompartmentId": COMPARTMENT,
        "namespace": "app_stats",
        "query": 'cpu[1m]{host = "h1"}.mean() > 2',
        "severity": "WARNING",
        "destinations": [TOPIC],
        "isEnabled": True,
    }
    async with sessions.begin() as session:
        return await oracle_alarms.create_alarm(req_of(session, settings, body=body))


async def test_logs_are_written_and_searched(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    async with sessions.begin() as session:
        group = await oracle_logs.create_group(
            req_of(
                session, cloud_settings, body={"compartmentId": COMPARTMENT, "displayName": "app"}
            )
        )
    async with sessions.begin() as session:
        log = await oracle_logs.create_log(
            req_of(
                session,
                cloud_settings,
                args={"logGroupId": group["id"]},
                body={"displayName": "web", "logType": "CUSTOM"},
            )
        )
    batch = {
        "specversion": "1.0",
        "logEntryBatches": [
            {
                "entries": [
                    {"data": "ERROR disk full", "id": ENTRY},
                    {
                        "data": "INFO ok",
                        "id": "6f3c1c0e-3f7e-4b7e-9d2a-1f0e9a6b2c12",
                        "time": "2027-01-01T11:30:00Z",
                    },
                ],
                "source": "host1",
                "type": "app.logs",
                "defaultlogentrytime": "2027-01-01T11:59:00Z",
            }
        ],
    }
    async with sessions.begin() as session:
        await oracle_ingest.put_logs(
            req_of(session, cloud_settings, args={"logId": log["id"]}, body=batch)
        )
    search = {
        "timeStart": "2027-01-01T11:00:00Z",
        "timeEnd": "2027-01-01T12:00:00Z",
        "searchQuery": f"search \"{COMPARTMENT}/app\" | where logContent = '*ERROR*'",
        "isReturnFieldInfo": True,
    }
    async with sessions.begin() as session:
        reply = await oracle_search.search_logs(req_of(session, cloud_settings, body=search))
    assert [item["data"]["logContent"] for item in reply.body["results"]] == ["ERROR disk full"]
    assert reply.body["summary"] == {"resultCount": 1, "fieldCount": len(reply.body["fields"])}
    assert {"fieldName": "source", "fieldType": "STRING"} in reply.body["fields"]


async def test_duplicates_and_bad_batches_are_refused(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    body = {"compartmentId": COMPARTMENT, "displayName": "dup"}
    async with sessions.begin() as session:
        await oracle_logs.create_group(req_of(session, cloud_settings, body=body))
    with pytest.raises(Problem):
        async with sessions.begin() as session:
            await oracle_logs.create_group(req_of(session, cloud_settings, body=body))
    with pytest.raises(Problem):
        async with sessions.begin() as session:
            await oracle_ingest.put_logs(
                req_of(
                    session,
                    cloud_settings,
                    args={"logId": "ocid1.log.oc1..none"},
                    body={"specversion": "2.0"},
                )
            )


async def test_metrics_are_written_and_summarized(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    body = metric_body(5)
    bad = {
        "namespace": "oci_bad",
        "name": "x",
        "compartmentId": COMPARTMENT,
        "dimensions": {"a": "b"},
        "datapoints": [{"timestamp": "2027-01-01T11:59:30Z", "value": 1}],
    }
    body["metricData"].append(bad)
    async with sessions.begin() as session:
        reply = await oracle_metrics.post_data(req_of(session, cloud_settings, body=body))
    assert reply.body["failedMetricsCount"] == 1
    query = {
        "namespace": "app_stats",
        "query": 'cpu[1m]{host = "h1"}.mean()',
        "startTime": "2027-01-01T11:00:00Z",
        "endTime": "2027-01-01T12:00:00Z",
    }
    async with sessions.begin() as session:
        data = await oracle_metrics.summarize(
            req_of(session, cloud_settings, query={"compartmentId": COMPARTMENT}, body=query)
        )
    assert data.body[0]["aggregatedDatapoints"] == [
        {"timestamp": "2027-01-01T11:59:00.000Z", "value": 5.0}
    ]


async def test_an_alarm_fires_and_is_seen(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    view = await make_alarm(sessions, cloud_settings)
    async with sessions.begin() as session:
        row = await oracle_alarms.row_of(req_of(session, cloud_settings), view["id"])
        judged = await oracle_alarms.evaluate(session, row, NOW)
    assert judged.state == alarms.State.ALARM
    async with sessions.begin() as session:
        status = await oracle_alarms.status_list(
            req_of(session, cloud_settings, query={"compartmentId": COMPARTMENT})
        )
    assert status.body[0]["status"] == "FIRING"


async def test_a_suppression_keeps_the_state(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    view = await make_alarm(sessions, cloud_settings)
    window = {
        "alarmId": view["id"],
        "timeSuppressFrom": "2027-01-01T11:00:00Z",
        "timeSuppressUntil": "2027-01-01T13:00:00Z",
    }
    async with sessions.begin() as session:
        await oracle_suppress.create_suppression(req_of(session, cloud_settings, body=window))
    async with sessions.begin() as session:
        row = await oracle_alarms.row_of(req_of(session, cloud_settings), view["id"])
        judged = await oracle_alarms.evaluate(session, row, NOW)
    assert judged.state is None
