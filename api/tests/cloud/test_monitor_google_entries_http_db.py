"""Cloud Logging's entries and logs through the HTTP door, on the database: write, list with a
filter
and pages, tail, list logs and delete a log, with their refusals, and the gRPC forms of the
log-based
metrics and the tail through the same calls. The keys are made in the test, and the background loop
is not started. No cloud is called."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.cloud import monitor
from app.cloud.call import Refused

from .secrets_support import jwt, rsa_pair, store_key

EMAIL = "svc@local.iam.gserviceaccount.com"
AUDIENCE = "https://logging.googleapis.com/"
ALL = "mon-all"
OK_ONLY = "mon-ok"
RESOURCE = {"type": "global", "labels": {"project_id": "P"}}


def ago(seconds: float) -> str:
    """An RFC 3339 time in UTC, the given seconds before now, with microseconds."""
    return (datetime.now(UTC) - timedelta(seconds=seconds)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Door:
    """The HTTP door with a signed token for each key. A token names its key by its kid."""

    def __init__(self, http: httpx.AsyncClient, private: Any) -> None:
        self.http = http
        self.private = private

    def token(self, kid: str) -> str:
        issued = int(datetime.now(UTC).timestamp())
        claims = {"iss": EMAIL, "aud": AUDIENCE, "iat": issued, "exp": issued + 600}
        return jwt(self.private, {"alg": "RS256", "kid": kid}, claims)

    async def call(
        self,
        method: str,
        path: str,
        kid: str = ALL,
        body: Any = None,
        params: dict[str, str] | None = None,
        content: bytes | None = None,
    ) -> httpx.Response:
        headers = {"authorization": f"Bearer {self.token(kid)}"}
        return await self.http.request(
            method, path, headers=headers, json=body, params=params, content=content
        )


@pytest.fixture
async def door(cloud: FastAPI) -> AsyncIterator[Door]:
    private, public = rsa_pair()
    await store_key(
        cloud,
        id=ALL,
        cloud="google",
        public_key=public,
        settings={"client_email": EMAIL},
        monitor_prefix="projects/P",
    )
    await store_key(
        cloud,
        id=OK_ONLY,
        cloud="google",
        public_key=public,
        settings={"client_email": EMAIL},
        monitor_prefix="projects/P/logs/ok",
    )
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Door(http, private)


def write_body(
    entries: list[dict[str, Any]], log: str = "projects/P/logs/app%2Fweb", **extra: Any
) -> dict[str, Any]:
    return {"logName": log, "resource": RESOURCE, "entries": entries} | extra


async def written(
    door: Door, log: str = "projects/P/logs/app%2Fweb", kid: str = ALL
) -> list[dict[str, Any]]:
    response = await door.call(
        "POST", "/v2/entries:list", kid=kid, body={"resourceNames": ["projects/P"]}
    )
    assert response.status_code == 200
    return [entry for entry in response.json()["entries"] if entry["logName"] == log]


# Writes.


async def test_entries_are_written_and_listed_with_a_filter(door: Door) -> None:
    body = write_body(
        [
            {"textPayload": "hello", "severity": "INFO", "timestamp": ago(30), "insertId": "a"},
            {"jsonPayload": {"code": 5}, "timestamp": ago(20), "labels": {"k": "v"}},
        ]
    )
    response = await door.call("POST", "/v2/entries:write", body=body)
    assert response.status_code == 200
    assert response.json() == {}
    listed = await door.call(
        "POST",
        "/v2/entries:list",
        body={"resourceNames": ["projects/P"], "filter": "jsonPayload.code=5"},
    )
    entries = listed.json()["entries"]
    assert [entry["jsonPayload"] for entry in entries] == [{"code": 5}]
    assert entries[0]["logName"] == "projects/P/logs/app%2Fweb"
    assert entries[0]["labels"] == {"k": "v"}
    assert entries[0]["resource"] == RESOURCE
    text = await door.call(
        "POST", "/v2/entries:list", body={"resourceNames": ["projects/P"], "filter": "insertId=a"}
    )
    assert [entry["textPayload"] for entry in text.json()["entries"]] == ["hello"]


async def test_a_regular_expression_in_a_filter_runs_over_the_text(door: Door) -> None:
    await door.call(
        "POST",
        "/v2/entries:write",
        body=write_body(
            [
                {"textPayload": "ok: started", "timestamp": ago(5)},
                {"textPayload": "error: stopped", "timestamp": ago(4)},
            ]
        ),
    )
    listed = await door.call(
        "POST",
        "/v2/entries:list",
        body={"resourceNames": ["projects/P"], "filter": 'textPayload=~"^ok"'},
    )
    assert [entry["textPayload"] for entry in listed.json()["entries"]] == ["ok: started"]


async def test_a_severity_filter_compares_the_scale(door: Door) -> None:
    await door.call(
        "POST",
        "/v2/entries:write",
        body=write_body(
            [
                {"textPayload": "low", "severity": "INFO", "timestamp": ago(5)},
                {"textPayload": "high", "severity": "ERROR", "timestamp": ago(4)},
            ]
        ),
    )
    listed = await door.call(
        "POST",
        "/v2/entries:list",
        body={"resourceNames": ["projects/P"], "filter": "severity>=WARNING"},
    )
    assert [entry["textPayload"] for entry in listed.json()["entries"]] == ["high"]


async def test_a_write_takes_the_default_log_and_resource(door: Door) -> None:
    body = {
        "logName": "projects/P/logs/app%2Fweb",
        "resource": RESOURCE,
        "labels": {"d": "1"},
        "entries": [{"textPayload": "defaulted", "timestamp": ago(3)}],
    }
    assert (await door.call("POST", "/v2/entries:write", body=body)).status_code == 200
    entries = await written(door)
    assert [entry["textPayload"] for entry in entries] == ["defaulted"]
    assert entries[0]["labels"] == {"d": "1"}


async def test_a_dry_run_persists_nothing(door: Door) -> None:
    response = await door.call(
        "POST",
        "/v2/entries:write",
        body=write_body([{"textPayload": "never", "timestamp": ago(3)}], dryRun=True),
    )
    assert response.status_code == 200
    assert await written(door) == []


async def test_a_partly_bad_batch_writes_the_good_entries_when_asked(door: Door) -> None:
    response = await door.call(
        "POST",
        "/v2/entries:write",
        body=write_body(
            [
                {"textPayload": "good", "timestamp": ago(3)},
                {"textPayload": "bad", "severity": "LOUD"},
            ],
            partialSuccess=True,
        ),
    )
    assert response.status_code == 400
    error = response.json()["error"]
    assert error["status"] == "INVALID_ARGUMENT"
    assert set(error["details"][0]["logEntryErrors"]) == {"1"}
    assert [entry["textPayload"] for entry in await written(door)] == ["good"]


@pytest.mark.parametrize(
    "body",
    [
        {"entries": "not a list"},
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": "x"}] * 1001,
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": ["not an object"],
        },
        {"resource": RESOURCE, "entries": [{"textPayload": "no log"}]},
        {"logName": "projects/P/logs/app%2Fweb", "entries": [{"textPayload": "no resource"}]},
        {"logName": "app%2Fweb", "resource": RESOURCE, "entries": [{"textPayload": "bad name"}]},
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": "two", "jsonPayload": {}}],
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": 5}],
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"jsonPayload": "x"}],
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": "x", "severity": "LOUD"}],
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": "x", "labels": "flat"}],
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": "x", "insertId": 7}],
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": "x", "timestamp": "yesterday"}],
        },
        {
            "logName": "projects/P/logs/app%2Fweb",
            "resource": RESOURCE,
            "entries": [{"textPayload": "x"}],
            "partialSuccess": "yes",
        },
    ],
)
async def test_a_bad_write_is_refused_and_nothing_is_written(
    door: Door, body: dict[str, Any]
) -> None:
    response = await door.call("POST", "/v2/entries:write", body=body)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == 400
    assert await written(door) == []


async def test_a_write_body_that_is_not_json_is_refused(door: Door) -> None:
    response = await door.call("POST", "/v2/entries:write", content=b"{not json")
    assert response.status_code == 400


async def test_a_write_to_another_log_is_denied_to_a_narrow_key(door: Door) -> None:
    denied = await door.call(
        "POST",
        "/v2/entries:write",
        kid=OK_ONLY,
        body=write_body([{"textPayload": "no", "timestamp": ago(3)}], log="projects/P/logs/other"),
    )
    assert denied.status_code == 403
    allowed = await door.call(
        "POST",
        "/v2/entries:write",
        kid=OK_ONLY,
        body=write_body([{"textPayload": "yes", "timestamp": ago(3)}], log="projects/P/logs/ok"),
    )
    assert allowed.status_code == 200


async def test_more_than_the_logs_a_read_may_name_is_refused(door: Door) -> None:
    for start in (0, 1000):
        names = range(start, min(start + 1000, 1001))
        body = {
            "entries": [
                {"logName": f"projects/P/logs/l{index}", "resource": RESOURCE, "textPayload": "x"}
                for index in names
            ]
        }
        assert (await door.call("POST", "/v2/entries:write", body=body)).status_code == 200
    listed = await door.call("POST", "/v2/entries:list", body={"resourceNames": ["projects/P"]})
    assert listed.status_code == 429


# Lists.


async def test_pages_follow_the_order_and_the_token(door: Door) -> None:
    await door.call(
        "POST",
        "/v2/entries:write",
        body=write_body(
            [
                {"textPayload": "a", "timestamp": ago(30)},
                {"textPayload": "b", "timestamp": ago(20)},
                {"textPayload": "c", "timestamp": ago(10)},
            ]
        ),
    )
    first = await door.call(
        "POST",
        "/v2/entries:list",
        body={
            "resourceNames": ["projects/P"],
            "orderBy": "timestamp desc",
            "pageSize": 2,
        },
    )
    body = first.json()
    assert [entry["textPayload"] for entry in body["entries"]] == ["c", "b"]
    assert "nextPageToken" in body
    second = await door.call(
        "POST",
        "/v2/entries:list",
        body={
            "resourceNames": ["projects/P"],
            "orderBy": "timestamp desc",
            "pageSize": 2,
            "pageToken": body["nextPageToken"],
        },
    )
    assert [entry["textPayload"] for entry in second.json()["entries"]] == ["a"]
    assert "nextPageToken" not in second.json()


@pytest.mark.parametrize(
    "body",
    [
        {"resourceNames": []},
        {"resourceNames": ["projects/P"] * 101},
        {"resourceNames": [5]},
        {"resourceNames": ["x"]},
        {"resourceNames": ["projects/P"], "orderBy": "name"},
        {"resourceNames": ["projects/P"], "orderBy": ["timestamp asc"]},
        {"resourceNames": ["projects/P"], "pageSize": -1},
        {"resourceNames": ["projects/P"], "pageSize": "many"},
        {"resourceNames": ["projects/P"], "pageToken": "!!"},
        {"resourceNames": ["projects/P"], "pageToken": "eyJ4IjoxfQ"},
        {"resourceNames": ["projects/P"], "filter": 5},
        {"resourceNames": ["projects/P"], "filter": "(severity>=ERROR"},
        {"resourceNames": ["projects/P"], "filter": "NOT " * 25 + "textPayload=x"},
        {"resourceNames": ["projects/P"], "filter": "(" * 25 + "textPayload=x" + ")" * 25},
        {"resourceNames": ["projects/P"], "filter": "textPayload=x " * 2000},
    ],
)
async def test_a_bad_list_is_refused(door: Door, body: dict[str, Any]) -> None:
    response = await door.call("POST", "/v2/entries:list", body=body)
    assert response.status_code == 400


# Tail.


async def test_tail_gives_the_entries_of_the_last_window(door: Door) -> None:
    await door.call(
        "POST",
        "/v2/entries:write",
        body=write_body(
            [
                {"textPayload": "old", "timestamp": "2020-01-01T00:00:00Z"},
                {"textPayload": "recent", "timestamp": ago(1)},
            ]
        ),
    )
    tail = await door.call(
        "POST",
        "/v2/entries:tail",
        body={
            "resourceNames": ["projects/P"],
            "bufferWindow": "60s",
        },
    )
    assert tail.status_code == 200
    assert [entry["textPayload"] for entry in tail.json()["entries"]] == ["recent"]
    assert tail.json()["suppressionInfo"] == []
    narrow = await door.call(
        "POST",
        "/v2/entries:tail",
        kid=OK_ONLY,
        body={
            "resourceNames": ["projects/P"],
            "bufferWindow": "60s",
        },
    )
    assert narrow.json()["entries"] == []


@pytest.mark.parametrize("window", ["abc", "1", "-1s", "61s", "nans", "inf", 5])
async def test_a_bad_buffer_window_is_refused(door: Door, window: Any) -> None:
    response = await door.call(
        "POST",
        "/v2/entries:tail",
        body={
            "resourceNames": ["projects/P"],
            "bufferWindow": window,
        },
    )
    assert response.status_code == 400


async def test_tail_without_a_visible_log_gives_nothing(door: Door) -> None:
    response = await door.call(
        "POST", "/v2/entries:tail", kid=OK_ONLY, body={"resourceNames": ["projects/Q"]}
    )
    assert response.status_code == 200
    assert response.json() == {"entries": [], "suppressionInfo": []}


# Logs.


async def test_logs_are_listed_a_page_at_a_time_and_only_the_visible_ones(door: Door) -> None:
    for log in ("a", "b", "c", "ok"):
        await door.call(
            "POST",
            "/v2/entries:write",
            body=write_body(
                [{"textPayload": log, "timestamp": ago(3)}], log=f"projects/P/logs/{log}"
            ),
        )
    first = await door.call("GET", "/v2/projects/P/logs", params={"pageSize": "2"})
    assert first.status_code == 200
    assert len(first.json()["logNames"]) == 2
    token = first.json()["nextPageToken"]
    second = await door.call(
        "GET", "/v2/projects/P/logs", params={"pageSize": "2", "pageToken": token}
    )
    assert len(second.json()["logNames"]) == 2
    assert "nextPageToken" not in second.json()
    narrow = await door.call("GET", "/v2/projects/P/logs", kid=OK_ONLY)
    assert narrow.json()["logNames"] == ["projects/P/logs/ok"]


@pytest.mark.parametrize("params", [{"pageSize": "x"}, {"pageSize": "-2"}, {"pageToken": "!!"}])
async def test_a_bad_log_page_is_refused(door: Door, params: dict[str, str]) -> None:
    response = await door.call("GET", "/v2/projects/P/logs", params=params)
    assert response.status_code == 400


async def test_a_log_is_deleted_of_its_entries_and_kept_by_name(door: Door) -> None:
    await door.call(
        "POST", "/v2/entries:write", body=write_body([{"textPayload": "x", "timestamp": ago(3)}])
    )
    log_path = f"/v2/projects/P/logs/{quote('app/web', safe='')}"
    denied = await door.call(
        "DELETE", f"/v2/projects/P/logs/{quote('other', safe='')}", kid=OK_ONLY
    )
    assert denied.status_code == 403
    missing = await door.call("DELETE", f"/v2/projects/P/logs/{quote('nothing', safe='')}")
    assert missing.status_code == 404
    deleted = await door.call("DELETE", log_path)
    assert deleted.status_code == 200
    assert deleted.json() == {}
    assert await written(door) == []
    names = await door.call("GET", "/v2/projects/P/logs")
    assert "projects/P/logs/app%2Fweb" in names.json()["logNames"]


# The same calls over gRPC: the log-based metric forms and the tail, through the same handlers.


async def grpc(
    cloud: FastAPI, settings: config.Settings, door: Door, path: str, body: dict[str, Any]
) -> dict[str, Any]:
    headers = {"authorization": f"Bearer {door.token(ALL)}"}
    return await monitor.call_json(
        path,
        headers,
        body,
        request_id="grpc-test",
        sessions=cloud.state.sessions,
        settings=settings,
    )


async def test_log_metrics_are_made_read_changed_and_deleted_over_grpc(
    cloud: FastAPI, cloud_settings: config.Settings, door: Door
) -> None:
    service = "/google.logging.v2.MetricsServiceV2"
    made = await grpc(
        cloud,
        cloud_settings,
        door,
        f"{service}/CreateLogMetric",
        {
            "parent": "projects/P",
            "metric": {"name": "m1", "filter": "severity>=ERROR"},
        },
    )
    assert made["name"] == "projects/P/metrics/m1"
    got = await grpc(
        cloud,
        cloud_settings,
        door,
        f"{service}/GetLogMetric",
        {"metricName": "projects/P/metrics/m1"},
    )
    assert got["filter"] == "severity>=ERROR"
    listed = await grpc(
        cloud, cloud_settings, door, f"{service}/ListLogMetrics", {"parent": "projects/P"}
    )
    assert [metric["name"] for metric in listed["metrics"]] == ["projects/P/metrics/m1"]
    changed = await grpc(
        cloud,
        cloud_settings,
        door,
        f"{service}/UpdateLogMetric",
        {
            "metricName": "projects/P/metrics/m1",
            "metric": {"name": "m1", "filter": "severity>=WARNING"},
        },
    )
    assert changed["filter"] == "severity>=WARNING"
    await grpc(
        cloud,
        cloud_settings,
        door,
        f"{service}/DeleteLogMetric",
        {"metricName": "projects/P/metrics/m1"},
    )
    listed = await grpc(
        cloud, cloud_settings, door, f"{service}/ListLogMetrics", {"parent": "projects/P"}
    )
    assert listed.get("metrics", []) == []


async def test_a_tail_over_grpc_is_the_one_message_of_the_window(
    cloud: FastAPI, cloud_settings: config.Settings, door: Door
) -> None:
    await door.call(
        "POST", "/v2/entries:write", body=write_body([{"textPayload": "now", "timestamp": ago(1)}])
    )
    tail = await grpc(
        cloud,
        cloud_settings,
        door,
        "/google.logging.v2.LoggingServiceV2/TailLogEntries",
        {
            "resourceNames": ["projects/P"],
            "bufferWindow": "60s",
        },
    )
    assert [entry["textPayload"] for entry in tail["entries"]] == ["now"]


async def test_a_grpc_call_with_no_form_is_not_found(
    cloud: FastAPI, cloud_settings: config.Settings, door: Door
) -> None:
    with pytest.raises(Refused) as raised:
        await grpc(
            cloud, cloud_settings, door, "/google.logging.v2.MetricsServiceV2/NoSuchMethod", {}
        )
    assert raised.value.status == 404
