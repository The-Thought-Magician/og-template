"""Oracle's monitor calls through the HTTP door: every operation of the four path groups, and their
refusals. Calls are signed the way the official client signs them, with keys made in the test. No
cloud is called, and the background loop is not started."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.models import CloudTopic

from .secrets_support import rsa_pair, store_key
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

TENANCY = "ocid1.tenancy.oc1..aaa"
MONITOR = f"{TENANCY}/ocid1.user.oc1..mon/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
LIMITED = f"{TENANCY}/ocid1.user.oc1..lim/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
COMP = "ocid1.compartment.oc1..comp"
OTHER_COMP = "ocid1.compartment.oc1..other"
TOPIC = "ocid1.onstopic.oc1..pages"
ENTRY = "6f3c1c0e-3f7e-4b7e-9d2a-1f0e9a6b2c11"
LOGS = "/20200531"
INGEST = "/20200831"
SEARCH = "/20190909"
MONITOR_PATH = "/20180401"


def at(minutes: int) -> str:
    """An RFC 3339 time in UTC, the given minutes from now."""
    return (datetime.now(UTC) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def stream(value: float, **changes: Any) -> dict[str, Any]:
    """One metric stream of a PostMetricData call, a minute old."""
    base: dict[str, Any] = {
        "namespace": "app_stats",
        "name": "cpu",
        "compartmentId": COMP,
        "dimensions": {"host": "h1"},
        "datapoints": [{"timestamp": at(-1), "value": value}],
    }
    return base | changes


@pytest.fixture
async def monitor_api(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """A key that may use every name, as a key made without a monitor prefix may not; this one has
    an empty prefix, so it may."""
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id=MONITOR,
        cloud="oracle",
        public_key=public,
        queue_prefix="",
        group_prefix="",
        monitor_prefix="",
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, MONITOR)


@pytest.fixture
async def limited_monitor_api(oracle_app: FastAPI) -> AsyncIterator[Api]:
    """A key that may use only the names that start with `app-`."""
    private, public = rsa_pair()
    await store_key(
        oracle_app,
        id=LIMITED,
        cloud="oracle",
        public_key=public,
        queue_prefix="app-",
        group_prefix="app-",
        monitor_prefix="app-",
    )
    transport = httpx.ASGITransport(oracle_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Api(http, private, LIMITED)


async def seed_topic(app: FastAPI) -> None:
    """A Notifications topic of this tenancy, named `pages`, that an alarm may send to."""
    async with app.state.sessions.begin() as session:
        session.add(
            CloudTopic(cloud="oracle", scope=TENANCY, name="pages", settings={"ocid": TOPIC})
        )


async def make_group(api: Api, name: str, compartment: str = COMP) -> dict[str, Any]:
    reply = await api.send(
        "POST", f"{LOGS}/logGroups", {"compartmentId": compartment, "displayName": name}
    )
    assert reply.status_code == 200
    return reply.json()


async def make_log(
    api: Api, group_id: str, name: str = "web", configuration: dict[str, Any] | None = None
) -> dict[str, Any]:
    body: dict[str, Any] = {"displayName": name, "logType": "CUSTOM"}
    if configuration is not None:
        body["configuration"] = configuration
    reply = await api.send("POST", f"{LOGS}/logGroups/{group_id}/logs", body)
    assert reply.status_code == 200
    return reply.json()


async def make_alarm(
    api: Api, name: str = "hot", destinations: list[str] | None = None
) -> dict[str, Any]:
    body = {
        "displayName": name,
        "compartmentId": COMP,
        "metricCompartmentId": COMP,
        "namespace": "app_stats",
        "query": 'cpu[1m]{host = "h1"}.mean() > 2',
        "severity": "WARNING",
        "destinations": destinations or [TOPIC],
        "isEnabled": True,
    }
    reply = await api.send("POST", f"{MONITOR_PATH}/alarms", body)
    assert reply.status_code == 200
    return reply.json()


# Log groups, logs and the ingestion and search that read them ----------------------------------


async def test_log_groups_and_logs_over_the_door(monitor_api: Api) -> None:
    api = monitor_api
    app = await make_group(api, "app")
    other = await make_group(api, "other")
    duplicate = await api.send(
        "POST", f"{LOGS}/logGroups", {"compartmentId": COMP, "displayName": "app"}
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["code"] == "IncorrectState"
    page = await api.send("GET", f"{LOGS}/logGroups", query=f"compartmentId={COMP}&limit=1")
    assert page.status_code == 200 and len(page.json()) == 1
    assert page.headers["opc-next-page"] == "1"
    assert (
        await api.send("GET", f"{LOGS}/logGroups", query=f"compartmentId={COMP}&sortBy=DISPLAYNAME")
    ).status_code == 200
    assert (
        await api.send("GET", f"{LOGS}/logGroups", query=f"compartmentId={COMP}&sortBy=BAD")
    ).status_code == 400
    assert (await api.send("GET", f"{LOGS}/logGroups")).status_code == 400
    assert (await api.send("GET", f"{LOGS}/logGroups/{app['id']}")).json()["id"] == app["id"]
    assert (await api.send("GET", f"{LOGS}/logGroups/ocid1.loggroup.oc1..none")).status_code == 404
    described = await api.send("PUT", f"{LOGS}/logGroups/{app['id']}", {"description": "web logs"})
    assert described.json()["description"] == "web logs"
    conditional = await api.send(
        "PUT", f"{LOGS}/logGroups/{app['id']}", {}, headers={"if-match": "x"}
    )
    assert conditional.status_code == 412
    assert conditional.json()["code"] == "NoEtagMatch"

    log = await make_log(api, app["id"], "web", {"source": {"service": "objectstorage"}})
    assert log["lifecycleState"] == "ACTIVE"
    assert (
        await api.send(
            "POST", f"{LOGS}/logGroups/{app['id']}/logs", {"displayName": "x", "logType": "BAD"}
        )
    ).status_code == 400
    too_long = {"displayName": "x", "logType": "CUSTOM", "retentionDuration": 45}
    assert (
        await api.send("POST", f"{LOGS}/logGroups/{app['id']}/logs", too_long)
    ).status_code == 400
    assert (
        await api.send("POST", f"{LOGS}/logGroups/{app['id']}/logs", {"logType": "CUSTOM"})
    ).status_code == 400
    listed = await api.send(
        "GET", f"{LOGS}/logGroups/{app['id']}/logs", query="sortBy=DISPLAYNAME&sortOrder=DESC"
    )
    assert [item["id"] for item in listed.json()] == [log["id"]]
    assert (
        await api.send("GET", f"{LOGS}/logGroups/{app['id']}/logs", query="sortBy=BAD")
    ).status_code == 400
    got = await api.send("GET", f"{LOGS}/logGroups/{app['id']}/logs/{log['id']}")
    assert got.json()["sourceService"] == "objectstorage"
    assert (
        await api.send("GET", f"{LOGS}/logGroups/{other['id']}/logs/{log['id']}")
    ).status_code == 404
    renamed = await api.send(
        "PUT", f"{LOGS}/logGroups/{app['id']}/logs/{log['id']}", {"displayName": "web2"}
    )
    assert renamed.json()["displayName"] == "web2"
    assert (
        await api.send(
            "PUT", f"{LOGS}/logGroups/{app['id']}/logs/{log['id']}", {}, headers={"if-match": "x"}
        )
    ).status_code == 412
    assert (await api.send("DELETE", f"{LOGS}/logGroups/{app['id']}")).status_code == 409

    moved = await api.send(
        "POST",
        f"{LOGS}/logGroups/{app['id']}/logs/{log['id']}/actions/changeLogGroup",
        {"logGroupId": other["id"]},
    )
    assert moved.status_code == 200
    assert (
        await api.send("GET", f"{LOGS}/logGroups/{other['id']}/logs/{log['id']}")
    ).status_code == 200
    assert (
        await api.send("DELETE", f"{LOGS}/logGroups/{other['id']}/logs/{log['id']}")
    ).status_code == 204
    assert (
        await api.send("GET", f"{LOGS}/logGroups/{other['id']}/logs/{log['id']}")
    ).status_code == 404
    assert (await api.send("DELETE", f"{LOGS}/logGroups/{app['id']}")).status_code == 204

    compartment = await api.send(
        "POST",
        f"{LOGS}/logGroups/{other['id']}/actions/changeCompartment",
        {"compartmentId": OTHER_COMP},
    )
    assert compartment.status_code == 200
    assert (
        await api.send(
            "POST",
            f"{LOGS}/logGroups/{other['id']}/actions/changeCompartment",
            {},
            headers={"if-match": "x"},
        )
    ).status_code == 412
    assert (await api.send("DELETE", f"{LOGS}/logGroups/{other['id']}")).status_code == 204
    assert (await api.send("DELETE", f"{LOGS}/logGroups/{other['id']}")).status_code == 404


async def test_entries_are_ingested_and_searched_over_the_door(monitor_api: Api) -> None:
    api = monitor_api
    group = await make_group(api, "app")
    log = await make_log(api, group["id"])
    batch = {
        "specversion": "1.0",
        "logEntryBatches": [
            {
                "entries": [
                    {"data": "ERROR disk full", "id": ENTRY},
                    {
                        "data": "INFO ok",
                        "id": "6f3c1c0e-3f7e-4b7e-9d2a-1f0e9a6b2c12",
                        "time": at(-2),
                    },
                ],
                "source": "host1",
                "type": "app.logs",
                "defaultlogentrytime": at(-1),
            }
        ],
    }
    pushed = await api.send("POST", f"{INGEST}/logs/{log['id']}/actions/push", batch)
    assert pushed.status_code == 200
    assert (
        await api.send("POST", f"{INGEST}/logs/{log['id']}/actions/push", {"specversion": "2.0"})
    ).status_code == 400
    assert (
        await api.send("POST", f"{INGEST}/logs/ocid1.log.oc1..none/actions/push", batch)
    ).status_code == 404
    bad_id = {
        "specversion": "1.0",
        "logEntryBatches": [
            {
                "entries": [{"data": "x", "id": "no"}],
                "source": "s",
                "type": "t",
                "defaultlogentrytime": at(-1),
            }
        ],
    }
    assert (
        await api.send("POST", f"{INGEST}/logs/{log['id']}/actions/push", bad_id)
    ).status_code == 400

    search = {
        "timeStart": at(-60),
        "timeEnd": at(5),
        "searchQuery": f"search \"{COMP}/app\" | where logContent = '*ERROR*'",
        "isReturnFieldInfo": True,
    }
    found = await api.send("POST", f"{SEARCH}/search", search, query="limit=10")
    assert found.status_code == 200
    assert [item["data"]["logContent"] for item in found.json()["results"]] == ["ERROR disk full"]
    assert {"fieldName": "source", "fieldType": "STRING"} in found.json()["fields"]
    assert (await api.send("POST", f"{SEARCH}/search", search, query="page=x")).status_code == 400


async def test_search_refusals_over_the_door(monitor_api: Api) -> None:
    api = monitor_api
    group = await make_group(api, "app")
    await make_log(api, group["id"])
    base = {"timeStart": at(-60), "timeEnd": at(5)}
    query = lambda text: {**base, "searchQuery": text}  # noqa: E731
    refused = [
        query("not a query"),
        query(f"search \"{COMP}/app\" | where logContent = '{'a' * 300}*'"),
        query(f'search "{COMP}/app" | where ' + "not " * 100 + "true"),
        query(f'search "{COMP}/app" | where ' + "a+" * 700 + "a"),
        {**base, "searchQuery": f'search "{COMP}/app"', "timeEnd": base["timeStart"]},
        {"timeStart": at(-60 * 24 * 40), "timeEnd": at(5), "searchQuery": f'search "{COMP}/app"'},
        {**base, "searchQuery": 'search "not-a-compartment"'},
    ]
    for body in refused:
        reply = await api.send("POST", f"{SEARCH}/search", body)
        assert reply.status_code == 400, body
    missing = await api.send("POST", f"{SEARCH}/search", query(f'search "{COMP}/nothing"'))
    assert missing.status_code == 404


async def test_saved_searches_and_agent_configurations_over_the_door(monitor_api: Api) -> None:
    api = monitor_api
    text = f'search "{COMP}/app" | where logContent = "x"'
    saved = await api.send(
        "POST", f"{LOGS}/logSavedSearches", {"name": "errs", "query": text, "compartmentId": COMP}
    )
    assert saved.status_code == 200
    search_id = saved.json()["id"]
    assert (
        await api.send(
            "POST",
            f"{LOGS}/logSavedSearches",
            {"name": "bad", "query": "nope", "compartmentId": COMP},
        )
    ).status_code == 400
    assert (await api.send("GET", f"{LOGS}/logSavedSearches", query="name=errs")).json()[0][
        "id"
    ] == search_id
    assert (await api.send("GET", f"{LOGS}/logSavedSearches/{search_id}")).json()["name"] == "errs"
    assert (
        await api.send("PUT", f"{LOGS}/logSavedSearches/{search_id}", {"name": "errs2"})
    ).json()["name"] == "errs2"
    assert (
        await api.send("PUT", f"{LOGS}/logSavedSearches/{search_id}", {}, headers={"if-match": "x"})
    ).status_code == 412
    moved = await api.send(
        "POST",
        f"{LOGS}/logSavedSearches/{search_id}/actions/changeCompartment",
        {"compartmentId": OTHER_COMP},
    )
    assert moved.json()["compartmentId"] == OTHER_COMP
    assert (await api.send("DELETE", f"{LOGS}/logSavedSearches/{search_id}")).status_code == 204
    assert (await api.send("GET", f"{LOGS}/logSavedSearches/{search_id}")).status_code == 404

    agent = await api.send(
        "POST",
        f"{LOGS}/unifiedAgentConfigurations",
        {"displayName": "agent1", "compartmentId": COMP},
    )
    assert agent.status_code == 200
    agent_id = agent.json()["id"]
    listed = await api.send("GET", f"{LOGS}/unifiedAgentConfigurations", query="displayName=agent1")
    assert [item["id"] for item in listed.json()] == [agent_id]
    assert (
        await api.send("GET", f"{LOGS}/unifiedAgentConfigurations/{agent_id}")
    ).status_code == 200
    renamed = await api.send(
        "PUT", f"{LOGS}/unifiedAgentConfigurations/{agent_id}", {"displayName": "agent2"}
    )
    assert renamed.json()["displayName"] == "agent2"
    moved = await api.send(
        "POST",
        f"{LOGS}/unifiedAgentConfigurations/{agent_id}/actions/changeCompartment",
        {"compartmentId": OTHER_COMP},
    )
    assert moved.json()["compartmentId"] == OTHER_COMP
    assert (
        await api.send("DELETE", f"{LOGS}/unifiedAgentConfigurations/{agent_id}")
    ).status_code == 204
    assert (
        await api.send("DELETE", f"{LOGS}/unifiedAgentConfigurations/{agent_id}")
    ).status_code == 404


async def test_work_requests_and_services_over_the_door(monitor_api: Api) -> None:
    api = monitor_api
    assert (await api.send("GET", f"{LOGS}/workRequests")).json() == []
    work = f"{LOGS}/workRequests/ocid1.workrequest.oc1..x"
    assert (await api.send("GET", work)).status_code == 404
    assert (await api.send("DELETE", work)).status_code == 404
    assert (await api.send("GET", f"{work}/errors")).status_code == 404
    assert (await api.send("GET", f"{work}/logs")).status_code == 404
    group = await make_group(api, "svc")
    await make_log(api, group["id"], "svc-log", {"source": {"service": "objectstorage"}})
    services = await api.send("GET", f"{LOGS}/v2/registry/services", query=f"compartmentId={COMP}")
    assert services.json() == [{"name": "objectstorage"}]
    assert (await api.send("GET", f"{LOGS}/v2/registry/services")).status_code == 400


# Metrics -----------------------------------------------------------------------------------------


async def test_metrics_are_written_listed_and_summarized_over_the_door(monitor_api: Api) -> None:
    api = monitor_api
    bad = stream(1, namespace="oci_bad")
    written = await api.send(
        "POST",
        f"{MONITOR_PATH}/metrics",
        {"metricData": [stream(5), bad], "batchAtomicity": "NON_ATOMIC"},
    )
    assert written.status_code == 200
    assert written.json()["failedMetricsCount"] == 1
    assert (
        await api.send(
            "POST",
            f"{MONITOR_PATH}/metrics",
            {"metricData": [stream(5), bad], "batchAtomicity": "ATOMIC"},
        )
    ).status_code == 400
    assert (
        await api.send("POST", f"{MONITOR_PATH}/metrics", {"metricData": [bad]})
    ).status_code == 400
    assert (
        await api.send("POST", f"{MONITOR_PATH}/metrics", {"metricData": []})
    ).status_code == 400
    assert (
        await api.send(
            "POST",
            f"{MONITOR_PATH}/metrics",
            {"metricData": [stream(5)], "batchAtomicity": "MAYBE"},
        )
    ).status_code == 400
    too_many = {"metricData": [stream(5)] * 51}
    assert (await api.send("POST", f"{MONITOR_PATH}/metrics", too_many)).json()[
        "code"
    ] == "LimitExceeded"
    future = {"metricData": [stream(5, datapoints=[{"timestamp": at(60), "value": 1}])]}
    assert (await api.send("POST", f"{MONITOR_PATH}/metrics", future)).status_code == 400

    listed = await api.send(
        "POST", f"{MONITOR_PATH}/metrics/actions/listMetrics", {}, query=f"compartmentId={COMP}"
    )
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()] == ["cpu"]
    assert (
        await api.send("POST", f"{MONITOR_PATH}/metrics/actions/listMetrics", {})
    ).status_code == 400

    summary = {
        "namespace": "app_stats",
        "query": 'cpu[1m]{host = "h1"}.mean()',
        "startTime": at(-30),
        "endTime": at(5),
    }
    data = await api.send(
        "POST",
        f"{MONITOR_PATH}/metrics/actions/summarizeMetricsData",
        summary,
        query=f"compartmentId={COMP}",
    )
    assert data.status_code == 200
    assert data.json()[0]["aggregatedDatapoints"][0]["value"] == 5.0
    refused = [
        {**summary, "resolution": "5m"},
        {**summary, "startTime": at(5), "endTime": at(-30)},
        {**summary, "startTime": at(-60 * 24 * 8)},
        {**summary, "query": 'cpu[1m]{host = "h1"}.mean() > 1 && cpu[1m]{host = "h1"}.mean() > 1'},
        {**summary, "query": "cpu[1m]{host = 'h1'}.mean()"},
    ]
    for body in refused:
        reply = await api.send(
            "POST",
            f"{MONITOR_PATH}/metrics/actions/summarizeMetricsData",
            body,
            query=f"compartmentId={COMP}",
        )
        assert reply.status_code == 400, body
    assert (
        await api.send("POST", f"{MONITOR_PATH}/metrics/actions/summarizeMetricsData", summary)
    ).status_code == 400


# Alarms, their history and their suppressions ----------------------------------------------------


async def test_alarms_over_the_door(monitor_api: Api, oracle_app: FastAPI) -> None:
    api = monitor_api
    await seed_topic(oracle_app)
    alarm = await make_alarm(api, destinations=[TOPIC, TOPIC])
    alarm_id = alarm["id"]
    assert alarm["lifecycleState"] == "ACTIVE"
    assert (await api.send("GET", f"{MONITOR_PATH}/alarms/{alarm_id}")).json()[
        "displayName"
    ] == "hot"
    assert (
        len((await api.send("GET", f"{MONITOR_PATH}/alarms", query=f"compartmentId={COMP}")).json())
        == 1
    )
    assert (await api.send("GET", f"{MONITOR_PATH}/alarms", query="")).status_code == 400
    status = await api.send(
        "GET", f"{MONITOR_PATH}/alarms/status", query=f"compartmentId={COMP}&status=OK"
    )
    assert status.status_code == 200
    assert status.json()[0]["ruleName"] == "BASE"
    history = await api.send("GET", f"{MONITOR_PATH}/alarms/{alarm_id}/history")
    assert history.json() == {"entries": []}
    assert (
        await api.send(
            "GET",
            f"{MONITOR_PATH}/alarms/{alarm_id}/history",
            query="alarmHistorytype=RULE_HISTORY",
        )
    ).json() == {"entries": []}
    assert (
        await api.send(
            "GET", f"{MONITOR_PATH}/alarms/{alarm_id}/history", query="alarmHistorytype=BOGUS"
        )
    ).status_code == 400
    assert (
        await api.send(
            "GET", f"{MONITOR_PATH}/alarms/{alarm_id}/history", query="timestampLessThan=x"
        )
    ).status_code == 400
    states = await api.send(
        "POST", f"{MONITOR_PATH}/alarms/{alarm_id}/actions/retrieveDimensionStates", {}
    )
    assert states.json() == {"entries": []}
    assert (
        await api.send(
            "POST",
            f"{MONITOR_PATH}/alarms/{alarm_id}/actions/retrieveDimensionStates",
            {"ruleName": ["x"]},
        )
    ).status_code == 400

    renamed = await api.send(
        "PUT", f"{MONITOR_PATH}/alarms/{alarm_id}", {"displayName": "hot2", "destinations": [TOPIC]}
    )
    assert renamed.json()["displayName"] == "hot2"
    assert (
        await api.send("PUT", f"{MONITOR_PATH}/alarms/{alarm_id}", {}, headers={"if-match": "x"})
    ).status_code == 412
    assert (
        await api.send(
            "PUT",
            f"{MONITOR_PATH}/alarms/{alarm_id}",
            {"destinations": ["ocid1.onstopic.oc1..none"]},
        )
    ).status_code == 404
    moved = await api.send(
        "POST",
        f"{MONITOR_PATH}/alarms/{alarm_id}/actions/changeCompartment",
        {"compartmentId": OTHER_COMP},
    )
    assert moved.status_code == 200
    assert (
        await api.send("DELETE", f"{MONITOR_PATH}/alarms/{alarm_id}", headers={"if-match": "x"})
    ).status_code == 412
    assert (await api.send("DELETE", f"{MONITOR_PATH}/alarms/{alarm_id}")).status_code == 204
    assert (await api.send("GET", f"{MONITOR_PATH}/alarms/{alarm_id}")).status_code == 404


async def test_alarm_refusals_over_the_door(monitor_api: Api, oracle_app: FastAPI) -> None:
    api = monitor_api
    await seed_topic(oracle_app)
    base = {
        "displayName": "x",
        "compartmentId": COMP,
        "metricCompartmentId": COMP,
        "namespace": "app_stats",
        "query": 'cpu[1m]{host = "h1"}.mean() > 2',
        "severity": "WARNING",
        "destinations": [TOPIC],
        "isEnabled": True,
    }
    refused = [
        {**base, "severity": "LOUD"},
        {**base, "query": 'cpu[1m]{host = "h1"}.mean()'},
        {**base, "query": 'cpu[5m]{host = "h1"}.mean() > 2'},
        {**base, "pendingDuration": "soon"},
        {**base, "messageFormat": "XML"},
        {**base, "overrides": [{"ruleName": "BASE"}]},
        {**base, "destinations": []},
        {**base, "suppression": {"timeSuppressFrom": at(5), "timeSuppressUntil": at(-5)}},
    ]
    for body in refused:
        reply = await api.send("POST", f"{MONITOR_PATH}/alarms", body)
        assert reply.status_code == 400, body
    unknown = await api.send(
        "POST", f"{MONITOR_PATH}/alarms", {**base, "destinations": ["ocid1.onstopic.oc1..none"]}
    )
    assert unknown.status_code == 404
    assert (await api.send("GET", f"{MONITOR_PATH}/alarms/status")).status_code == 400
    assert (
        await api.send("GET", f"{MONITOR_PATH}/alarms/ocid1.alarm.oc1..none/history")
    ).status_code == 404


async def test_suppressions_over_the_door(monitor_api: Api, oracle_app: FastAPI) -> None:
    api = monitor_api
    await seed_topic(oracle_app)
    alarm = await make_alarm(api)
    window = {
        "alarmId": alarm["id"],
        "displayName": "deploy",
        "timeSuppressFrom": at(-10),
        "timeSuppressUntil": at(60),
    }
    made = await api.send("POST", f"{MONITOR_PATH}/alarmSuppressions", window)
    assert made.status_code == 200
    suppression_id = made.json()["id"]
    ends_first = {**window, "timeSuppressUntil": at(-20)}
    assert (
        await api.send("POST", f"{MONITOR_PATH}/alarmSuppressions", ends_first)
    ).status_code == 400
    unknown_alarm = {**window, "alarmId": "ocid1.alarm.oc1..none"}
    assert (
        await api.send("POST", f"{MONITOR_PATH}/alarmSuppressions", unknown_alarm)
    ).status_code == 404
    listed = await api.send(
        "GET", f"{MONITOR_PATH}/alarmSuppressions", query=f"alarmId={alarm['id']}"
    )
    assert [item["id"] for item in listed.json()] == [suppression_id]
    assert (
        await api.send("GET", f"{MONITOR_PATH}/alarmSuppressions/{suppression_id}")
    ).status_code == 200
    history = await api.send(
        "POST", f"{MONITOR_PATH}/alarms/{alarm['id']}/actions/summarizeAlarmSuppressionHistory", {}
    )
    assert [item["alarmSuppressionId"] for item in history.json()] == [suppression_id]
    removed = await api.send(
        "POST",
        f"{MONITOR_PATH}/alarms/{alarm['id']}/actions/removeSuppression",
        {"alarmSuppressionId": suppression_id},
    )
    assert removed.json()["id"] == alarm["id"]
    assert (
        await api.send("GET", f"{MONITOR_PATH}/alarmSuppressions/{suppression_id}")
    ).status_code == 404

    second = await api.send(
        "POST",
        f"{MONITOR_PATH}/alarmSuppressions",
        {"displayName": "again", "timeSuppressFrom": at(-1), "timeSuppressUntil": at(30)},
    )
    second_id = second.json()["id"]
    assert (
        await api.send("POST", f"{MONITOR_PATH}/alarms/{alarm['id']}/actions/removeSuppression", {})
    ).status_code == 200
    assert (
        await api.send("DELETE", f"{MONITOR_PATH}/alarmSuppressions/{second_id}")
    ).status_code == 204
    assert (
        await api.send("DELETE", f"{MONITOR_PATH}/alarmSuppressions/{second_id}")
    ).status_code == 404


# Keys, names and the door itself -----------------------------------------------------------------


async def test_a_limited_key_sees_and_makes_only_its_names(
    monitor_api: Api, limited_monitor_api: Api
) -> None:
    team = await make_group(monitor_api, "team")
    assert (
        await limited_monitor_api.send("GET", f"{LOGS}/logGroups/{team['id']}")
    ).status_code == 404
    assert (
        await limited_monitor_api.send(
            "POST", f"{LOGS}/logGroups", {"compartmentId": COMP, "displayName": "team-x"}
        )
    ).status_code == 404
    mine = await make_group(limited_monitor_api, "app-web")
    listed = await limited_monitor_api.send(
        "GET", f"{LOGS}/logGroups", query=f"compartmentId={COMP}"
    )
    assert [item["displayName"] for item in listed.json()] == ["app-web"]
    assert (
        await limited_monitor_api.send("GET", f"{LOGS}/logGroups/{mine['id']}")
    ).status_code == 200
    denied = await limited_monitor_api.send(
        "POST",
        f"{MONITOR_PATH}/alarmSuppressions",
        {"displayName": "team-x", "timeSuppressFrom": at(-1), "timeSuppressUntil": at(5)},
    )
    assert denied.status_code == 404


async def test_the_door_refuses_unsigned_and_unknown_calls(monitor_api: Api) -> None:
    api = monitor_api
    query = f"compartmentId={COMP}"
    unsigned = await api.send("GET", f"{LOGS}/logGroups", query=query, sign=False)
    assert unsigned.status_code == 401
    assert unsigned.json()["code"] == "NotAuthenticated"
    wrong_key = await api.send(
        "GET", f"{LOGS}/logGroups", query=query, key=f"{TENANCY}/ocid1.user.oc1..zzz/aa"
    )
    assert wrong_key.status_code == 401
    forged = Api(api.http, rsa_pair()[0], MONITOR)
    assert (await forged.send("GET", f"{LOGS}/logGroups", query=query)).status_code == 401
    assert (await api.send("GET", f"{LOGS}/nothing")).status_code == 404
    assert (await api.send("PATCH", f"{LOGS}/logGroups", sign=False)).status_code == 405
    repeated = await api.send("GET", f"{LOGS}/logGroups", query="compartmentId=a&compartmentId=b")
    assert repeated.status_code == 400
    not_json = await api.send("POST", f"{LOGS}/logGroups", raw=b"[1]")
    assert not_json.status_code == 400
    assert (await api.send("POST", f"{LOGS}/logGroups", raw=b"{")).status_code == 400
