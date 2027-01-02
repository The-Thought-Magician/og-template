"""Google's gRPC door and the filter's refusals, with no database: every served gRPC method has a
REST
form, the forms name the right method, path, query and body, an error reply is raised as a refusal
over gRPC, and the filter refuses what it must and compares dates and times without a crash."""

from typing import Any, cast

import pytest

from app.cloud.call import Refused
from app.cloud.monitor import google_filter, google_grpc
from app.cloud.monitor.budget import Budget
from app.cloud.monitor.common import Problem

LOG = "/google.logging.v2."
MON = "/google.monitoring.v3."


def test_every_served_method_has_a_form() -> None:
    for service, methods in google_grpc.MONITOR_METHODS.items():
        for method, _, _ in methods:
            assert f"{MON}{service}/{method}" in google_grpc.FORMS, f"{service}/{method}"
    for service, methods in google_grpc.LOGGING_METHODS.items():
        for method, _, _ in methods:
            assert f"{LOG}{service}/{method}" in google_grpc.FORMS, f"{service}/{method}"
    assert f"{LOG}LoggingServiceV2/TailLogEntries" in google_grpc.FORMS


@pytest.mark.parametrize(
    ("path", "body", "expected"),
    [
        (
            f"{LOG}ConfigServiceV2/ListSinks",
            {"parent": "projects/P", "pageSize": 3, "pageToken": "t"},
            ("GET", "/v2/projects/P/sinks", {"pageSize": ["3"], "pageToken": ["t"]}, {}),
        ),
        (
            f"{LOG}ConfigServiceV2/CreateSink",
            {
                "parent": "projects/P",
                "sink": {"name": "s1", "destination": "storage.googleapis.com/b"},
                "uniqueWriterIdentity": True,
            },
            (
                "POST",
                "/v2/projects/P/sinks",
                {"uniqueWriterIdentity": ["true"]},
                {"name": "s1", "destination": "storage.googleapis.com/b"},
            ),
        ),
        (
            f"{LOG}ConfigServiceV2/UpdateSink",
            {
                "sinkName": "projects/P/sinks/s1",
                "sink": {"destination": "storage.googleapis.com/c"},
                "updateMask": "destination",
            },
            (
                "PATCH",
                "/v2/projects/P/sinks/s1",
                {"updateMask": ["destination"]},
                {"destination": "storage.googleapis.com/c"},
            ),
        ),
        (
            f"{LOG}ConfigServiceV2/DeleteSink",
            {"sinkName": "projects/P/sinks/s1"},
            ("DELETE", "/v2/projects/P/sinks/s1", {}, {}),
        ),
        (
            f"{LOG}ConfigServiceV2/CreateBucket",
            {
                "parent": "projects/P/locations/global",
                "bucketId": "b1",
                "bucket": {"retentionDays": 7},
            },
            (
                "POST",
                "/v2/projects/P/locations/global/buckets",
                {"bucketId": ["b1"]},
                {"retentionDays": 7},
            ),
        ),
        (
            f"{LOG}ConfigServiceV2/CreateView",
            {
                "parent": "projects/P/locations/global/buckets/b1",
                "viewId": "v1",
                "view": {"filter": "x=1"},
            },
            (
                "POST",
                "/v2/projects/P/locations/global/buckets/b1/views",
                {"viewId": ["v1"]},
                {"filter": "x=1"},
            ),
        ),
        (
            f"{LOG}ConfigServiceV2/UpdateSettings",
            {
                "name": "projects/P/settings",
                "settings": {"disableDefaultSink": True},
                "updateMask": "disableDefaultSink",
            },
            (
                "PATCH",
                "/v2/projects/P/settings/settings",
                {"updateMask": ["disableDefaultSink"]},
                {"disableDefaultSink": True},
            ),
        ),
        (
            f"{LOG}MetricsServiceV2/UpdateLogMetric",
            {"metricName": "projects/P/metrics/m1", "metric": {"name": "m1", "filter": "x=1"}},
            ("PUT", "/v2/projects/P/metrics/m1", {}, {"name": "m1", "filter": "x=1"}),
        ),
        (
            f"{LOG}MetricsServiceV2/GetLogMetric",
            {"metricName": "projects/P/metrics/nginx/requests"},
            ("GET", "/v2/projects/P/metrics/nginx/requests", {}, {}),
        ),
        (
            f"{LOG}LoggingServiceV2/TailLogEntries",
            {"resourceNames": ["projects/P"], "bufferWindow": "2s"},
            (
                "POST",
                "/v2/entries:tail",
                {},
                {"resourceNames": ["projects/P"], "bufferWindow": "2s"},
            ),
        ),
        (
            f"{MON}AlertPolicyService/UpdateAlertPolicy",
            {
                "updateMask": "enabled",
                "alertPolicy": {"name": "projects/P/alertPolicies/a1", "enabled": False},
            },
            (
                "PATCH",
                "/v3/projects/P/alertPolicies/a1",
                {"updateMask": ["enabled"]},
                {"name": "projects/P/alertPolicies/a1", "enabled": False},
            ),
        ),
    ],
)
def test_a_grpc_call_means_its_rest_call(
    path: str, body: dict[str, Any], expected: tuple[Any, ...]
) -> None:
    assert google_grpc.rest_form(path, body) == expected


def test_a_method_with_no_form_keeps_its_path() -> None:
    method, path, query, body = google_grpc.rest_form(f"{LOG}ConfigServiceV2/CreateLink", {"x": 1})
    assert (method, path, query, body) == ("POST", f"{LOG}ConfigServiceV2/CreateLink", {}, {"x": 1})


def test_the_services_are_built_with_one_handler_per_service() -> None:
    handlers = google_grpc.services(_never)
    assert len(handlers) == len(google_grpc.MONITOR_METHODS) + len(google_grpc.LOGGING_METHODS)


async def test_an_error_reply_is_raised_as_a_refusal() -> None:
    async def fake(path: str, headers: Any, body: Any) -> dict[str, Any]:
        return {"error": {"code": 400, "status": "INVALID_ARGUMENT", "message": "partly written"}}

    with pytest.raises(Refused) as raised:
        await google_grpc._checked(fake)("/x", {}, {})
    assert raised.value.status == 400
    assert raised.value.message == "partly written"


async def test_a_normal_reply_passes_through() -> None:
    async def fake(path: str, headers: Any, body: Any) -> dict[str, Any]:
        return {"name": "projects/P/sinks/s1"}

    assert await google_grpc._checked(fake)("/x", {}, {}) == {"name": "projects/P/sinks/s1"}


async def _never(path: str, headers: Any, body: Any) -> dict[str, Any]:
    raise AssertionError("not called at build time")


def test_a_filter_must_be_text_and_not_too_deep() -> None:
    assert google_filter.parse(cast(str, None)) is None
    with pytest.raises(Problem):
        google_filter.parse(cast(str, 5))
    with pytest.raises(Problem):
        google_filter.parse("-" * 30 + "textPayload=x")
    with pytest.raises(Problem):
        google_filter.parse("NOT " * 30 + "textPayload=x")


async def test_a_date_compares_with_a_time_without_a_crash() -> None:
    tree = google_filter.parse('timestamp<"2027-01-02"')
    flags = await google_filter.evaluate(tree, [{"timestamp": "2027-01-01T12:00:00Z"}], Budget())
    assert flags == [True]
    later = google_filter.parse('timestamp>"2027-01-02"')
    assert await google_filter.evaluate(
        later, [{"timestamp": "2027-01-01T12:00:00Z"}], Budget()
    ) == [False]


async def test_a_missing_or_zero_value_is_matched_as_its_text() -> None:
    tree = google_filter.parse('count=~"^0$"')
    assert await google_filter.evaluate(tree, [{"count": 0}, {}], Budget()) == [True, False]
