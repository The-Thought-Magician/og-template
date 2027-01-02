"""Google's monitor through the app's own routes, on the database: time series and their reads,
the query language, notification channels with their codes, alert policies with their pages, and
the config calls the routes hand on. Keys are made in the test, the background loop is not
started, and no cloud is called."""

import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from fastapi import FastAPI

from app import config
from app.cloud import keys
from app.cloud.monitor import google_alerts
from app.cloud.server import create_app
from tests.reset import empty_tables

JOBS = 'metric.type = "custom.googleapis.com/jobs"'
MQL = (
    'fetch global :: custom.googleapis.com/jobs | filter metric.label.queue == "a"'
    " | within 1h | every 60s | group_by [metric.label.queue], sum"
)


def at(minutes: int) -> str:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def self_signed(file: dict[str, Any], audience: str) -> str:
    """A JWT made the way the official client makes one, from the key file."""
    private = serialization.load_pem_private_key(file["private_key"].encode(), None)
    assert isinstance(private, rsa.RSAPrivateKey)
    email = file["client_email"]
    when = int(datetime.now(UTC).timestamp())
    head = {"alg": "RS256", "kid": file["private_key_id"], "typ": "JWT"}
    claims = {"iss": email, "sub": email, "aud": audience, "iat": when, "exp": when + 600}
    data = ".".join(_b64(json.dumps(part).encode()) for part in (head, claims))
    signature = private.sign(data.encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{data}.{_b64(signature)}"


def auth_for(key: dict[str, Any], api: str = "monitoring") -> dict[str, str]:
    return {"authorization": f"Bearer {self_signed(key, f'https://{api}.googleapis.com/')}"}


def series(value: float, minutes: int = 2, queue: str = "a") -> dict[str, Any]:
    return {
        "metric": {"type": "custom.googleapis.com/jobs", "labels": {"queue": queue}},
        "resource": {"type": "global", "labels": {"project_id": "P"}},
        "metricKind": "GAUGE",
        "valueType": "DOUBLE",
        "points": [{"interval": {"endTime": at(minutes)}, "value": {"doubleValue": value}}],
    }


def policy_body(display: str, channels: list[str] | None = None) -> dict[str, Any]:
    rule = {
        "displayName": "above one",
        "conditionThreshold": {
            "filter": JOBS,
            "comparison": "COMPARISON_GT",
            "thresholdValue": 1,
            "duration": "60s",
        },
    }
    return {
        "displayName": display,
        "combiner": "OR",
        "severity": "WARNING",
        "conditions": [rule],
        "notificationChannels": channels or [],
    }


@pytest.fixture
async def app(tables: None, cloud_settings: config.Settings) -> AsyncIterator[FastAPI]:
    built = create_app(cloud_settings)
    async with built.state.sessions.begin() as session:
        await empty_tables(session)
    yield built


@pytest.fixture
async def http(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def make_key(
    app: FastAPI, cloud_settings: config.Settings, monitor: str | None
) -> dict[str, Any]:
    async with app.state.sessions.begin() as session:
        return json.loads(await keys.make_google(session, cloud_settings, None, monitor=monitor))


@pytest.fixture
async def key(app: FastAPI, cloud_settings: config.Settings) -> dict[str, Any]:
    """A key that may use every name under projects/."""
    return await make_key(app, cloud_settings, "projects/")


async def channel(
    http: httpx.AsyncClient, headers: dict[str, str], display: str = "Ops", kind: str = "pubsub"
) -> dict[str, Any]:
    labels = {"channel_name": "ops-topic" if kind == "pubsub" else "#alerts"}
    made = await http.post(
        "/v3/projects/P/notificationChannels",
        headers=headers,
        json={"type": kind, "displayName": display, "labels": labels},
    )
    assert made.status_code == 200
    return made.json()


# Time series ------------------------------------------------------------------------------------


async def test_series_are_written_and_read_back(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await http.post(
        "/v3/projects/P/timeSeries", headers=headers, json={"timeSeries": [series(5)]}
    )
    assert made.status_code == 200
    full = await http.get(
        "/v3/projects/P/timeSeries",
        headers=headers,
        params={"filter": JOBS, "interval.startTime": at(60), "view": "FULL"},
    )
    assert full.status_code == 200
    assert full.json()["timeSeries"][0]["points"][0]["value"] == {"doubleValue": 5.0}
    headers_only = await http.get(
        "/v3/projects/P/timeSeries",
        headers=headers,
        params={"filter": JOBS, "interval.startTime": at(60), "view": "HEADERS"},
    )
    assert headers_only.json()["timeSeries"][0]["points"] == []


async def test_a_service_series_is_written_the_same_way(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    made = await http.post(
        "/v3/projects/P/timeSeries:createService",
        headers=auth_for(key),
        json={"timeSeries": [series(3)]},
    )
    assert made.status_code == 200


async def test_an_aligned_and_reduced_series_is_read(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.post("/v3/projects/P/timeSeries", headers=headers, json={"timeSeries": [series(5)]})
    read = await http.get(
        "/v3/projects/P/timeSeries",
        headers=headers,
        params={
            "filter": JOBS,
            "interval.startTime": at(60),
            "view": "FULL",
            "aggregation.alignmentPeriod": "60s",
            "aggregation.perSeriesAligner": "ALIGN_MEAN",
            "aggregation.crossSeriesReducer": "REDUCE_SUM",
            "aggregation.groupByFields": "metric.labels.queue",
        },
    )
    assert read.status_code == 200
    found = read.json()["timeSeries"]
    assert len(found) == 1
    assert found[0]["metric"]["labels"] == {"queue": "a"}
    assert {"doubleValue": 5.0} in [point["value"] for point in found[0]["points"]]


START = at(60)
TOO_OLD = at(60 * 24 * 30)


@pytest.mark.parametrize(
    "params",
    [
        {"filter": 'metric.labels.queue = "a"', "interval.startTime": START},
        {"filter": JOBS, "interval.startTime": START, "view": "BOGUS"},
        {"filter": JOBS, "interval.startTime": START, "orderBy": "name"},
        {
            "filter": JOBS,
            "interval.startTime": START,
            "aggregation.crossSeriesReducer": "REDUCE_SUM",
        },
        {"filter": JOBS},
        {"filter": JOBS, "interval.startTime": at(1), "interval.endTime": at(5)},
        {"filter": JOBS, "interval.startTime": START, "aggregation.alignmentPeriod": "60"},
        {
            "filter": JOBS,
            "interval.startTime": START,
            "aggregation.alignmentPeriod": "60s",
            "aggregation.perSeriesAligner": "ALIGN_BOGUS",
        },
        {
            "filter": JOBS,
            "interval.startTime": START,
            "aggregation.alignmentPeriod": "60s",
            "aggregation.crossSeriesReducer": "REDUCE_BOGUS",
        },
        {"filter": JOBS, "interval.startTime": TOO_OLD, "aggregation.alignmentPeriod": "1s"},
    ],
)
async def test_a_series_read_is_refused_when_it_is_not_one_this_server_does(
    http: httpx.AsyncClient, key: dict[str, Any], params: dict[str, str]
) -> None:
    read = await http.get("/v3/projects/P/timeSeries", headers=auth_for(key), params=params)
    assert read.status_code == 400


async def test_a_series_write_is_refused_when_it_is_malformed(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    too_many = {"timeSeries": [series(1, queue=str(index)) for index in range(201)]}
    assert (
        await http.post("/v3/projects/P/timeSeries", headers=headers, json=too_many)
    ).status_code == 400
    two_points = series(1)
    two_points["points"].append(two_points["points"][0])
    assert (
        await http.post(
            "/v3/projects/P/timeSeries", headers=headers, json={"timeSeries": [two_points]}
        )
    ).status_code == 400
    no_type = {"metric": {"labels": {}}, "resource": {"type": "global"}, "points": []}
    assert (
        await http.post(
            "/v3/projects/P/timeSeries", headers=headers, json={"timeSeries": [no_type]}
        )
    ).status_code == 400
    assert (
        await http.post("/v3/projects/P/timeSeries", headers=headers, json={"timeSeries": []})
    ).status_code == 400


async def test_series_are_denied_to_a_key_with_another_prefix(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings
) -> None:
    other = auth_for(await make_key(app, cloud_settings, "projects/Q/"))
    written = await http.post(
        "/v3/projects/P/timeSeries", headers=other, json={"timeSeries": [series(1)]}
    )
    assert written.status_code == 403
    read = await http.get(
        "/v3/projects/P/timeSeries",
        headers=other,
        params={"filter": JOBS, "interval.startTime": START},
    )
    assert read.status_code == 403


# The query language ------------------------------------------------------------------------------


async def test_a_query_reads_and_groups_the_points(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    await http.post("/v3/projects/P/timeSeries", headers=headers, json={"timeSeries": [series(5)]})
    res = await http.post("/v3/projects/P/timeSeries:query", headers=headers, json={"query": MQL})
    assert res.status_code == 200
    groups = res.json()["timeSeriesData"]
    assert groups[0]["labelValues"] == [{"stringValue": "a"}]
    assert {"doubleValue": 5.0} in [point["values"][0] for point in groups[0]["pointData"]]


@pytest.mark.parametrize(
    "query",
    [
        "",
        "nonsense",
        "fetch global :: custom.googleapis.com/jobs | join x",
        "fetch global :: custom.googleapis.com/jobs | within 3 years",
        "fetch global :: custom.googleapis.com/jobs | within 31d",
        "fetch global :: custom.googleapis.com/jobs | every 1s | within 30d",
        "fetch global :: custom.googleapis.com/jobs | group_by [metric.label.queue], median",
    ],
)
async def test_a_query_is_refused_when_it_is_not_one_this_server_runs(
    http: httpx.AsyncClient, key: dict[str, Any], query: str
) -> None:
    res = await http.post(
        "/v3/projects/P/timeSeries:query", headers=auth_for(key), json={"query": query}
    )
    assert res.status_code == 400


async def test_a_query_is_denied_to_a_key_with_another_prefix(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings
) -> None:
    other = auth_for(await make_key(app, cloud_settings, "projects/Q/"))
    res = await http.post("/v3/projects/P/timeSeries:query", headers=other, json={"query": MQL})
    assert res.status_code == 403


# Notification channels ---------------------------------------------------------------------------


async def test_a_channel_is_made_read_changed_and_removed(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await channel(http, headers, "Ops")
    name = made["name"]
    assert name.startswith("projects/P/notificationChannels/")
    assert made["verificationStatus"] == "UNVERIFIED"
    assert (await http.get(f"/v3/{name}", headers=headers)).json()["displayName"] == "Ops"
    patched = await http.patch(
        f"/v3/{name}",
        headers=headers,
        params={"updateMask": "displayName"},
        json={"displayName": "Ops 2"},
    )
    assert patched.status_code == 200
    assert patched.json()["displayName"] == "Ops 2"
    assert (await http.delete(f"/v3/{name}", headers=headers)).status_code == 200
    assert (await http.get(f"/v3/{name}", headers=headers)).status_code == 404


async def test_channels_are_filtered_ordered_and_paged(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    for display in ("c", "a", "b"):
        await channel(http, headers, display)
    path = "/v3/projects/P/notificationChannels"
    first = await http.get(
        path, headers=headers, params={"orderBy": "displayName", "pageSize": "2"}
    )
    body = first.json()
    assert [item["displayName"] for item in body["notificationChannels"]] == ["a", "b"]
    assert body["totalSize"] == 3
    second = await http.get(
        path,
        headers=headers,
        params={"orderBy": "displayName", "pageSize": "2", "pageToken": body["nextPageToken"]},
    )
    assert [item["displayName"] for item in second.json()["notificationChannels"]] == ["c"]
    assert "nextPageToken" not in second.json()
    desc = await http.get(path, headers=headers, params={"orderBy": "-displayName"})
    assert [item["displayName"] for item in desc.json()["notificationChannels"]] == ["c", "b", "a"]
    filtered = await http.get(path, headers=headers, params={"filter": 'displayName = "b"'})
    assert filtered.json()["totalSize"] == 1


async def test_a_channel_list_refuses_a_bad_order_size_token_or_other_list_token(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    for display in ("a", "b"):
        await channel(http, headers, display)
    path = "/v3/projects/P/notificationChannels"
    assert (await http.get(path, headers=headers, params={"orderBy": "labels"})).status_code == 400
    assert (await http.get(path, headers=headers, params={"pageSize": "-1"})).status_code == 400
    assert (await http.get(path, headers=headers, params={"pageToken": "!!!"})).status_code == 400
    first = await http.get(path, headers=headers, params={"pageSize": "1"})
    token = first.json()["nextPageToken"]
    other = await http.get(
        path,
        headers=headers,
        params={"pageSize": "1", "pageToken": token, "filter": 'displayName = "a"'},
    )
    assert other.status_code == 400


async def test_a_channel_write_is_refused_when_it_is_incomplete(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    no_type = await http.post(
        "/v3/projects/P/notificationChannels", headers=headers, json={"displayName": "x"}
    )
    assert no_type.status_code == 400
    bad_labels = await http.post(
        "/v3/projects/P/notificationChannels",
        headers=headers,
        json={"type": "pubsub", "labels": {"channel_name": 5}},
    )
    assert bad_labels.status_code == 400
    missing = await http.get("/v3/projects/P/notificationChannels/nope", headers=headers)
    assert missing.status_code == 404


async def test_a_channel_is_verified_with_its_code(
    http: httpx.AsyncClient, key: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(google_alerts.secrets, "randbelow", lambda n: 42)
    headers = auth_for(key)
    name = (await channel(http, headers))["name"]
    assert (
        await http.post(f"/v3/{name}:getVerificationCode", headers=headers, json={})
    ).status_code == 400
    sent = await http.post(f"/v3/{name}:sendVerificationCode", headers=headers, json={})
    assert sent.status_code == 200
    assert (await http.post(f"/v3/{name}:verify", headers=headers, json={})).status_code == 400
    assert (
        await http.post(f"/v3/{name}:verify", headers=headers, json={"code": "000041"})
    ).status_code == 400
    verified = await http.post(f"/v3/{name}:verify", headers=headers, json={"code": "000042"})
    assert verified.status_code == 200
    assert verified.json()["verificationStatus"] == "VERIFIED"
    code = await http.post(f"/v3/{name}:getVerificationCode", headers=headers, json={})
    assert code.status_code == 200
    assert code.json()["code"] == "000042"


async def test_a_code_is_used_up_by_wrong_tries_and_refused_when_expired(
    http: httpx.AsyncClient, key: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(google_alerts.secrets, "randbelow", lambda n: 42)
    headers = auth_for(key)
    name = (await channel(http, headers))["name"]
    await http.post(f"/v3/{name}:sendVerificationCode", headers=headers, json={})
    for _ in range(google_alerts.CODE_TRIES):
        wrong = await http.post(f"/v3/{name}:verify", headers=headers, json={"code": "000001"})
        assert wrong.status_code == 400
    assert (
        await http.post(f"/v3/{name}:verify", headers=headers, json={"code": "000042"})
    ).status_code == 400
    resent = await http.post(f"/v3/{name}:sendVerificationCode", headers=headers, json={})
    assert resent.status_code == 200
    monkeypatch.setattr(google_alerts, "CODE_LIFETIME", timedelta(seconds=-1))
    await http.post(f"/v3/{name}:sendVerificationCode", headers=headers, json={})
    expired = await http.post(f"/v3/{name}:verify", headers=headers, json={"code": "000042"})
    assert expired.status_code == 400


async def test_a_code_for_a_missing_channel_is_not_found(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    gone = "projects/P/notificationChannels/nope"
    assert (
        await http.post(f"/v3/{gone}:sendVerificationCode", headers=auth_for(key), json={})
    ).status_code == 404


async def test_a_channel_is_denied_to_a_key_with_another_prefix_or_none(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings, key: dict[str, Any]
) -> None:
    name = (await channel(http, auth_for(key)))["name"]
    other = auth_for(await make_key(app, cloud_settings, "projects/Q/"))
    assert (await http.get(f"/v3/{name}", headers=other)).status_code == 403
    assert (await channel_refused(http, other)) == 403
    nothing = auth_for(await make_key(app, cloud_settings, None))
    assert (await channel_refused(http, nothing)) == 403
    listed = await http.get("/v3/projects/P/notificationChannels", headers=nothing)
    assert listed.status_code == 200
    assert listed.json()["totalSize"] == 0


async def channel_refused(http: httpx.AsyncClient, headers: dict[str, str]) -> int:
    made = await http.post(
        "/v3/projects/P/notificationChannels",
        headers=headers,
        json={"type": "pubsub", "labels": {"channel_name": "t"}},
    )
    return made.status_code


# Alert policies ----------------------------------------------------------------------------------


async def test_a_policy_is_made_read_changed_and_removed(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    channel_name = (await channel(http, headers))["name"]
    made = await http.post(
        "/v3/projects/P/alertPolicies", headers=headers, json=policy_body("Jobs", [channel_name])
    )
    assert made.status_code == 200
    name = made.json()["name"]
    assert name.startswith("projects/P/alertPolicies/")
    assert (await http.get(f"/v3/{name}", headers=headers)).json()["notificationChannels"] == [
        channel_name
    ]
    patched = await http.patch(
        f"/v3/{name}",
        headers=headers,
        params={"updateMask": "displayName"},
        json={"displayName": "Jobs 2"},
    )
    assert patched.json()["displayName"] == "Jobs 2"
    replaced = await http.patch(f"/v3/{name}", headers=headers, json=policy_body("Jobs 3"))
    assert replaced.status_code == 200
    assert replaced.json()["displayName"] == "Jobs 3"
    assert (await http.delete(f"/v3/{name}", headers=headers)).status_code == 200
    assert (await http.get(f"/v3/{name}", headers=headers)).status_code == 404
    assert (await http.delete(f"/v3/{name}", headers=headers)).status_code == 404


async def test_policies_are_filtered_ordered_and_paged(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    for display in ("Jobs c", "Jobs a", "Jobs b"):
        await http.post("/v3/projects/P/alertPolicies", headers=headers, json=policy_body(display))
    path = "/v3/projects/P/alertPolicies"
    first = await http.get(
        path, headers=headers, params={"orderBy": "displayName", "pageSize": "2"}
    )
    body = first.json()
    assert [item["displayName"] for item in body["alertPolicies"]] == ["Jobs a", "Jobs b"]
    assert body["totalSize"] == 3
    second = await http.get(
        path,
        headers=headers,
        params={"orderBy": "displayName", "pageSize": "2", "pageToken": body["nextPageToken"]},
    )
    assert [item["displayName"] for item in second.json()["alertPolicies"]] == ["Jobs c"]
    desc = await http.get(path, headers=headers, params={"orderBy": "-displayName"})
    assert [item["displayName"] for item in desc.json()["alertPolicies"]] == [
        "Jobs c",
        "Jobs b",
        "Jobs a",
    ]
    filtered = await http.get(path, headers=headers, params={"filter": 'displayName = "Jobs b"'})
    assert filtered.json()["totalSize"] == 1
    assert (await http.get(path, headers=headers, params={"orderBy": "labels"})).status_code == 400
    assert (await http.get(path, headers=headers, params={"pageSize": "-1"})).status_code == 400
    assert (await http.get(path, headers=headers, params={"pageToken": "!!!"})).status_code == 400


@pytest.mark.parametrize(
    ("change", "status"),
    [
        ({"conditions": []}, 400),
        ({"conditions": [{"conditionSql": {"filter": JOBS}}]}, 400),
        ({"combiner": "XOR"}, 400),
        ({"severity": "FATAL"}, 400),
        ({"notificationChannels": ["projects/P/notificationChannels/nope"]}, 404),
        (
            {"notificationChannels": [f"projects/P/notificationChannels/c{n}" for n in range(51)]},
            400,
        ),
        (
            {
                "conditions": [
                    {
                        "conditionThreshold": {
                            "filter": JOBS,
                            "comparison": "GT",
                            "thresholdValue": 1,
                            "duration": "60s",
                        }
                    }
                ]
            },
            400,
        ),
        (
            {
                "conditions": [
                    {
                        "conditionThreshold": {
                            "filter": JOBS,
                            "comparison": "COMPARISON_GT",
                            "thresholdValue": 1,
                        }
                    }
                ]
            },
            400,
        ),
        (
            {"conditions": [{"conditionMatchedLog": {"filter": 'resource.type="gce_instance"'}}]},
            400,
        ),
    ],
)
async def test_a_policy_is_refused_when_a_part_is_not_one_this_server_has(
    http: httpx.AsyncClient, key: dict[str, Any], change: dict[str, Any], status: int
) -> None:
    body = {**policy_body("X"), **change}
    made = await http.post("/v3/projects/P/alertPolicies", headers=auth_for(key), json=body)
    assert made.status_code == status


async def test_a_policy_cannot_send_to_a_channel_outside_its_key(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings, key: dict[str, Any]
) -> None:
    channel_name = (await channel(http, auth_for(key)))["name"]
    limited = auth_for(await make_key(app, cloud_settings, "projects/P/alertPolicies/"))
    refused = await http.post(
        "/v3/projects/P/alertPolicies", headers=limited, json=policy_body("X", [channel_name])
    )
    assert refused.status_code == 404
    allowed = await http.post(
        "/v3/projects/P/alertPolicies", headers=limited, json=policy_body("Y")
    )
    assert allowed.status_code == 200


async def test_a_channel_type_with_no_service_is_refused_at_the_policy(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    chat = (await channel(http, headers, "Chat", kind="slack"))["name"]
    refused = await http.post(
        "/v3/projects/P/alertPolicies", headers=headers, json=policy_body("X", [chat])
    )
    assert refused.status_code == 400


async def test_a_policy_is_denied_to_a_key_with_another_prefix(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings, key: dict[str, Any]
) -> None:
    made = await http.post(
        "/v3/projects/P/alertPolicies", headers=auth_for(key), json=policy_body("X")
    )
    name = made.json()["name"]
    other = auth_for(await make_key(app, cloud_settings, "projects/Q/"))
    assert (
        await http.post("/v3/projects/P/alertPolicies", headers=other, json=policy_body("Y"))
    ).status_code == 403
    assert (await http.get(f"/v3/{name}", headers=other)).status_code == 403
    assert (
        await http.patch(f"/v3/{name}", headers=other, json=policy_body("Z"))
    ).status_code == 403
    assert (await http.delete(f"/v3/{name}", headers=other)).status_code == 403
    listed = await http.get("/v3/projects/P/alertPolicies", headers=other)
    assert listed.json()["totalSize"] == 0


async def test_a_policy_that_does_not_exist_is_not_found(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    gone = "projects/P/alertPolicies/nope"
    headers = auth_for(key)
    assert (await http.get(f"/v3/{gone}", headers=headers)).status_code == 404
    assert (
        await http.patch(f"/v3/{gone}", headers=headers, json=policy_body("X"))
    ).status_code == 404
    assert (await http.delete(f"/v3/{gone}", headers=headers)).status_code == 404


# Config calls the routes hand on, and the ones they refuse ----------------------------------------


async def test_copy_to_storage_is_refused_as_not_built(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    res = await http.post("/v2/entries:copy", headers=auth_for(key, "logging"), json={})
    assert res.status_code == 501


async def test_settings_are_read_and_merged_by_patch(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    first = await http.get("/v2/projects/P/settings", headers=headers)
    assert first.status_code == 200
    assert first.json()["name"] == "projects/P/settings"
    patched = await http.patch(
        "/v2/projects/P/settings", headers=headers, json={"kmsKeyName": "k1"}
    )
    assert patched.json()["kmsKeyName"] == "k1"
    again = await http.get("/v2/projects/P/settings", headers=headers)
    assert again.json()["kmsKeyName"] == "k1"
    cmek = await http.patch(
        "/v2/projects/P/cmekSettings", headers=headers, json={"kmsKeyName": "k2"}
    )
    assert cmek.status_code == 200
    assert cmek.json()["name"] == "projects/P/cmekSettings"


async def test_a_sink_is_made_read_changed_and_removed(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    made = await http.post(
        "/v2/projects/P/sinks",
        headers=headers,
        json={"name": "audit", "destination": "storage.googleapis.com/bucket-a"},
    )
    assert made.status_code == 200
    assert made.json()["name"] == "projects/P/sinks/audit"
    assert (await http.get("/v2/projects/P/sinks/audit", headers=headers)).status_code == 200
    listed = await http.get("/v2/projects/P/sinks", headers=headers)
    assert [sink["name"] for sink in listed.json()["sinks"]] == ["projects/P/sinks/audit"]
    patched = await http.patch(
        "/v2/projects/P/sinks/audit",
        headers=headers,
        params={"updateMask": "destination"},
        json={"destination": "bigquery.googleapis.com/projects/P/datasets/d"},
    )
    assert patched.status_code == 200
    replaced = await http.put(
        "/v2/projects/P/sinks/audit",
        headers=headers,
        json={"destination": "logging.googleapis.com/projects/P/logs/x"},
    )
    assert replaced.status_code == 200
    assert (await http.delete("/v2/projects/P/sinks/audit", headers=headers)).status_code == 200
    assert (await http.get("/v2/projects/P/sinks/audit", headers=headers)).status_code == 404


async def test_a_sink_is_refused_when_its_destination_or_name_is_wrong(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    bad_destination = {"name": "audit", "destination": "ftp://example"}
    assert (
        await http.post("/v2/projects/P/sinks", headers=headers, json=bad_destination)
    ).status_code == 400
    bad_name = {"name": "-bad", "destination": "storage.googleapis.com/bucket-a"}
    assert (
        await http.post("/v2/projects/P/sinks", headers=headers, json=bad_name)
    ).status_code == 400
    good = {"name": "audit", "destination": "storage.googleapis.com/bucket-a"}
    assert (await http.post("/v2/projects/P/sinks", headers=headers, json=good)).status_code == 200
    assert (await http.post("/v2/projects/P/sinks", headers=headers, json=good)).status_code == 409


async def test_a_log_is_listed_and_its_entries_deleted(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    wrote = await http.post(
        "/v2/entries:write",
        headers=headers,
        json={
            "entries": [
                {
                    "logName": "projects/P/logs/app",
                    "resource": {"type": "global"},
                    "textPayload": "hi",
                    "timestamp": at(2),
                }
            ]
        },
    )
    assert wrote.status_code == 200
    logs = await http.get("/v2/projects/P/logs", headers=headers)
    assert "projects/P/logs/app" in logs.json()["logNames"]
    assert (await http.delete("/v2/projects/P/logs/app", headers=headers)).status_code == 200
    assert (await http.delete("/v2/projects/P/logs/nope", headers=headers)).status_code == 404


async def test_buckets_are_answered_as_the_api_answers_them(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    base = "/v2/projects/P/locations/global/buckets"
    sync = await http.post(
        base, headers=headers, params={"bucketId": "b1"}, json={"retentionDays": 30}
    )
    assert sync.status_code == 200
    assert sync.json()["name"] == "projects/P/locations/global/buckets/b1"
    assert (await http.get(f"{base}/b1", headers=headers)).status_code == 200
    asynced = await http.post(
        f"{base}:createAsync", headers=headers, params={"bucketId": "b2"}, json={}
    )
    assert asynced.json()["done"] is True
    assert asynced.json()["response"]["name"] == "projects/P/locations/global/buckets/b2"
    updated = await http.post(f"{base}/b1:updateAsync", headers=headers, json={"retentionDays": 40})
    assert updated.json()["response"]["retentionDays"] == 40
    assert (await http.post(f"{base}/b1:undelete", headers=headers, json={})).status_code == 200
    assert (await http.delete(f"{base}/b2", headers=headers)).status_code == 200
    too_short = await http.post(
        base, headers=headers, params={"bucketId": "b3"}, json={"retentionDays": -1}
    )
    assert too_short.status_code == 400


async def test_resources_locations_and_checker_addresses_are_answered(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    # The Host names Cloud Logging: the locations below are Cloud Tasks' too, without the name.
    headers = auth_for(key, "logging") | {"host": "logging.localhost"}
    resources = await http.get("/v2/monitoredResourceDescriptors", headers=headers)
    assert resources.json()["resourceDescriptors"][0]["type"] == "global"
    location = await http.get("/v2/projects/P/locations/global", headers=headers)
    assert location.json()["locationId"] == "global"
    ips = await http.get("/v3/uptimeCheckIps", headers=auth_for(key))
    assert ips.json()["uptimeCheckIps"] == []
    assert (await http.get("/v2/projects/P", headers=headers)).status_code == 404


async def test_an_uptime_check_is_made_read_changed_and_refused_when_wrong(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await http.post(
        "/v3/projects/P/uptimeCheckConfigs",
        headers=headers,
        json={"displayName": "site", "period": "60s", "timeout": "10s", "httpCheck": {"path": "/"}},
    )
    assert made.status_code == 200
    name = made.json()["name"]
    assert name.startswith("projects/P/uptimeCheckConfigs/")
    listed = await http.get("/v3/projects/P/uptimeCheckConfigs", headers=headers)
    assert len(listed.json()["uptimeCheckConfigs"]) == 1
    assert (await http.get(f"/v3/{name}", headers=headers)).status_code == 200
    patched = await http.patch(
        f"/v3/{name}",
        headers=headers,
        params={"updateMask": "displayName"},
        json={"displayName": "site 2"},
    )
    assert patched.status_code == 200
    assert (await http.delete(f"/v3/{name}", headers=headers)).status_code == 200
    bad_period = {"period": "45s", "timeout": "10s", "httpCheck": {"path": "/"}}
    assert (
        await http.post("/v3/projects/P/uptimeCheckConfigs", headers=headers, json=bad_period)
    ).status_code == 400
    both = {"period": "60s", "timeout": "10s", "httpCheck": {"path": "/"}, "tcpCheck": {"port": 80}}
    assert (
        await http.post("/v3/projects/P/uptimeCheckConfigs", headers=headers, json=both)
    ).status_code == 400


# Keys with another prefix, and the config kinds refused when they are made ------------------------


async def test_config_is_denied_to_a_key_with_another_prefix(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings, key: dict[str, Any]
) -> None:
    made = await http.post(
        "/v2/projects/P/sinks",
        headers=auth_for(key, "logging"),
        json={"name": "audit", "destination": "storage.googleapis.com/bucket-a"},
    )
    assert made.status_code == 200
    other = auth_for(await make_key(app, cloud_settings, "projects/Q/"), "logging")
    sink = "/v2/projects/P/sinks/audit"
    new = {"name": "other", "destination": "storage.googleapis.com/bucket-b"}
    assert (await http.post("/v2/projects/P/sinks", headers=other, json=new)).status_code == 403
    assert (await http.get(sink, headers=other)).status_code == 403
    assert (await http.patch(sink, headers=other, json={})).status_code == 403
    assert (await http.put(sink, headers=other, json=new)).status_code == 403
    assert (await http.delete(sink, headers=other)).status_code == 403
    assert (await http.get("/v2/projects/P/settings", headers=other)).status_code == 403


async def test_a_config_item_is_refused_when_its_name_or_its_body_is_wrong(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    no_filter = {"name": "quiet"}
    exclusion = await http.post("/v2/projects/P/exclusions", headers=headers, json=no_filter)
    assert exclusion.status_code == 400
    bad_id = {"name": "bad id!", "filter": "severity>ERROR"}
    assert (
        await http.post("/v2/projects/P/exclusions", headers=headers, json=bad_id)
    ).status_code == 400
    metric = await http.post("/v2/projects/P/metrics", headers=headers, json={})
    assert metric.status_code == 400
    long_name = {"name": "m" * 1001, "filter": "severity>=ERROR"}
    assert (
        await http.post("/v2/projects/P/metrics", headers=headers, json=long_name)
    ).status_code == 400
    kept = {"name": "errors", "filter": "severity>=ERROR"}
    made = await http.post("/v2/projects/P/metrics", headers=headers, json=kept)
    assert made.json()["metricDescriptor"]["metricKind"] == "DELTA"
    uptime = "/v3/projects/P/uptimeCheckConfigs"
    assert (
        await http.post(uptime, headers=auth_for(key), json={"period": "7s"})
    ).status_code == 400
    assert (
        await http.post(uptime, headers=auth_for(key), json={"timeout": "abc"})
    ).status_code == 400
    assert (
        await http.post(uptime, headers=auth_for(key), json={"timeout": "90s"})
    ).status_code == 400
    both = {"httpCheck": {}, "tcpCheck": {}}
    assert (await http.post(uptime, headers=auth_for(key), json=both)).status_code == 400
    retained = {"retentionDays": "many"}
    buckets = "/v2/projects/P/locations/global/buckets"
    assert (
        await http.post(buckets, headers=headers, params={"bucketId": "b9"}, json=retained)
    ).status_code == 400


async def test_a_log_entries_read_is_refused_when_its_body_is_not_an_object(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    res = await http.post("/v2/entries:list", headers=auth_for(key, "logging"), json=[1])
    assert res.status_code == 400


# Policies, channels, queries, series, entries and config, each refusal and each kind -----------


async def test_a_policy_is_refused_when_a_condition_or_channel_or_threshold_is_wrong(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    policies = "/v3/projects/P/alertPolicies"
    not_object = {**policy_body("Bad"), "conditions": [5]}
    assert (await http.post(policies, headers=headers, json=not_object)).status_code == 400
    bad_comparison = policy_body("Bad")
    bad_comparison["conditions"][0]["conditionThreshold"]["comparison"] = "SIDEWAYS"
    assert (await http.post(policies, headers=headers, json=bad_comparison)).status_code == 400
    bad_value = policy_body("Bad")
    bad_value["conditions"][0]["conditionThreshold"]["thresholdValue"] = "many"
    assert (await http.post(policies, headers=headers, json=bad_value)).status_code == 400
    bad_channels = {**policy_body("Bad"), "notificationChannels": "ops"}
    assert (await http.post(policies, headers=headers, json=bad_channels)).status_code == 400


async def test_a_channel_is_changed_whole_without_a_mask_and_kept_while_a_code_waits(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    made = await channel(http, headers)
    changed = await http.patch(
        made["name"].replace("projects/P", "/v3/projects/P", 1),
        headers=headers,
        json={"type": "pubsub", "displayName": "Renamed", "labels": {"channel_name": "t2"}},
    )
    assert changed.json()["displayName"] == "Renamed"
    sent = await http.post(
        made["name"].replace("projects/P", "/v3/projects/P", 1) + ":sendVerificationCode",
        headers=headers,
    )
    assert sent.status_code == 200
    removed = await http.delete(
        made["name"].replace("projects/P", "/v3/projects/P", 1), headers=headers
    )
    assert removed.status_code == 200


async def test_a_timeseries_query_is_refused_when_its_filter_or_grouping_is_wrong(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    for queue in ("a", "b"):
        await http.post(
            "/v3/projects/P/timeSeries",
            headers=headers,
            json={"timeSeries": [series(2, queue=queue)]},
        )
    query = "/v3/projects/P/timeSeries:query"
    base = "fetch global :: custom.googleapis.com/jobs | within 1h | every 60s"
    wrong_filter = f"{base.replace('| within', '| filter metric.label.queue = "a" | within')}"
    assert (
        await http.post(query, headers=headers, json={"query": wrong_filter})
    ).status_code == 400
    assert (
        await http.post(query, headers=headers, json={"query": f"{base} | group_by"})
    ).status_code == 400
    other_resource = base.replace("fetch global", "fetch gce_instance")
    gce = await http.post(query, headers=headers, json={"query": other_resource})
    assert gce.status_code == 200
    assert gce.json()["timeSeriesData"] == []
    only_b = f'{base} | filter metric.label.queue == "b" | group_by [metric.label.queue], sum'
    assert (await http.post(query, headers=headers, json={"query": only_b})).json()[
        "timeSeriesData"
    ][0]["labelValues"] == [{"stringValue": "b"}]
    for reducer in ("sum", "min", "max", "count", "mean"):
        q = f"{base} | group_by [metric.label.queue], {reducer}"
        res = await http.post(query, headers=headers, json={"query": q})
        assert res.status_code == 200
    paged = await http.post(
        query,
        headers=headers,
        json={"query": f"{base} | group_by [metric.label.queue], sum", "pageSize": 1},
    )
    assert "nextPageToken" in paged.json()


async def test_a_series_write_is_refused_for_a_bad_item_and_a_read_is_paged(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key)
    bad = await http.post("/v3/projects/P/timeSeries", headers=headers, json={"timeSeries": [5]})
    assert bad.status_code == 400
    for queue in ("a", "b"):
        await http.post(
            "/v3/projects/P/timeSeries",
            headers=headers,
            json={"timeSeries": [series(1, queue=queue)]},
        )
    params = {"filter": JOBS, "interval.startTime": at(60), "pageSize": 1}
    first = await http.get("/v3/projects/P/timeSeries", headers=headers, params=params)
    assert "nextPageToken" in first.json()
    aligned = await http.get(
        "/v3/projects/P/timeSeries",
        headers=headers,
        params={
            "filter": JOBS,
            "interval.startTime": at(60),
            "view": "HEADERS",
            "aggregation.alignmentPeriod": "60s",
            "aggregation.perSeriesAligner": "ALIGN_MEAN",
        },
    )
    assert aligned.status_code == 200


async def test_log_entries_are_listed_by_project_and_refused_when_a_window_is_wrong(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    written = await http.post(
        "/v2/entries:write",
        headers=headers,
        json={
            "entries": [
                {
                    "logName": "projects/P/logs/plain",
                    "resource": {"type": "global"},
                    "textPayload": "no id",
                }
            ]
        },
    )
    assert written.status_code == 200
    by_project = await http.post(
        "/v2/entries:list", headers=headers, json={"projectIds": ["P"], "pageSize": 1}
    )
    assert by_project.status_code == 200
    assert "insertId" not in by_project.json()["entries"][0]
    tail = await http.post(
        "/v2/entries:tail",
        headers=headers,
        json={"resourceNames": ["projects/P"], "bufferWindow": "xs"},
    )
    assert tail.status_code == 400


async def test_a_config_item_is_denied_or_refused_by_its_kind(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    quiet = {"name": "quiet", "filter": "severity<ERROR", "disabled": True}
    assert (
        await http.post("/v2/projects/P/exclusions", headers=headers, json=quiet)
    ).status_code == 200
    metric = {
        "name": "m2",
        "filter": "severity>=ERROR",
        "metricDescriptor": {"metricKind": "GAUGE"},
    }
    assert (
        await http.post("/v2/projects/P/metrics", headers=headers, json=metric)
    ).status_code == 200
    buckets = "/v2/projects/P/locations/global/buckets"
    made = await http.post(
        buckets, headers=headers, params={"bucketId": "b5"}, json={"locked": True}
    )
    assert made.status_code == 200
    locked = await http.delete(f"{buckets}/b5", headers=headers)
    assert locked.status_code == 400
    settings = "/v2/projects/P/settings"
    assert (
        await http.patch(settings, headers=headers, json={"kmsKeyName": "k1"})
    ).status_code == 200
    assert (
        await http.patch(settings, headers=headers, json={"kmsKeyName": "k2"})
    ).status_code == 200
    other = auth_for(await make_key(app, cloud_settings, "projects/Q/"), "logging")
    assert (
        await http.patch("/v2/projects/P/sinks/audit", headers=other, json={})
    ).status_code == 403
    assert (await http.get("/v2/projects/P/settings", headers=other)).status_code == 403


async def test_a_view_is_made_under_a_bucket_and_a_uptime_check_is_refused_for_its_period(
    http: httpx.AsyncClient, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    view = await http.post(
        "/v2/projects/P/buckets/b5/views",
        headers=headers,
        params={"viewId": "v1"},
        json={"filter": 'severity>="ERROR"'},
    )
    assert view.status_code == 200
    bad_period = {"displayName": "Site", "period": "7s"}
    res = await http.post(
        "/v3/projects/P/uptimeCheckConfigs", headers=auth_for(key), json=bad_period
    )
    assert res.status_code == 400


async def test_a_condition_that_is_not_an_object_or_an_exclusion_over_the_limit_is_refused(
    http: httpx.AsyncClient, key: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = auth_for(key)
    scalar = {**policy_body("Bad"), "conditions": [{"conditionThreshold": 5}]}
    assert (
        await http.post("/v3/projects/P/alertPolicies", headers=headers, json=scalar)
    ).status_code == 400
    monkeypatch.setattr("app.cloud.monitor.google_config.MAX_EXCLUSIONS", 1)
    logging = auth_for(key, "logging")
    first = {"name": "one", "filter": "severity<ERROR"}
    assert (
        await http.post("/v2/projects/P/exclusions", headers=logging, json=first)
    ).status_code == 200
    second = {"name": "two", "filter": "severity<ERROR"}
    full = await http.post("/v2/projects/P/exclusions", headers=logging, json=second)
    assert full.status_code >= 400
    assert "at most 1 exclusions" in full.text


async def test_a_patch_with_a_mask_is_denied_to_another_prefix_and_skips_masked_fields_not_sent(
    http: httpx.AsyncClient, app: FastAPI, cloud_settings: config.Settings, key: dict[str, Any]
) -> None:
    headers = auth_for(key, "logging")
    sink = {"name": "audit", "destination": "storage.googleapis.com/bucket-a"}
    assert (await http.post("/v2/projects/P/sinks", headers=headers, json=sink)).status_code == 200
    other = auth_for(await make_key(app, cloud_settings, "projects/Q/"), "logging")
    denied = await http.patch(
        "/v2/projects/P/sinks/audit",
        headers=other,
        params={"updateMask": "destination"},
        json={"destination": "x"},
    )
    assert denied.status_code == 403
    unsent = await http.patch(
        "/v2/projects/P/sinks/audit",
        headers=headers,
        params={"updateMask": "writerIdentity"},
        json={"destination": "storage.googleapis.com/bucket-b"},
    )
    assert unsent.status_code == 200
    assert unsent.json()["destination"] == "storage.googleapis.com/bucket-a"


async def test_a_link_is_made_under_a_bucket_and_a_log_entry_is_listed_in_chunks(
    http: httpx.AsyncClient, key: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = auth_for(key, "logging")
    link = await http.post(
        "/v2/projects/P/buckets/b5/links", headers=headers, params={"linkId": "l1"}, json={}
    )
    assert link.status_code == 200
    monkeypatch.setattr("app.cloud.monitor.logs.CHUNK", 2)
    levels = ["INFO", "INFO", "ERROR", "INFO", "INFO"]
    entries = [
        {"logName": "projects/P/logs/app", "resource": {"type": "global"}, "severity": level}
        for level in levels
    ]
    assert (
        await http.post("/v2/entries:write", headers=headers, json={"entries": entries})
    ).status_code == 200
    found = await http.post(
        "/v2/entries:list",
        headers=headers,
        json={"resourceNames": ["projects/P"], "filter": "severity=ERROR", "pageSize": 1},
    )
    assert [entry["severity"] for entry in found.json()["entries"]] == ["ERROR"]
