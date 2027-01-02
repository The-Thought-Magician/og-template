"""Amazon's CloudWatch metric calls through the HTTP door, on the database: PutMetricData takes
values with or without counts and refuses a negative count, a datum without a name, and too many
dimensions; GetMetricStatistics gives percentiles as extended statistics; GetMetricData pages its
datapoints against the call's limit and refuses a query that is short of its parts; ListMetrics
filters by namespace, name and dimension; and a key without a monitor prefix sees no dashboards, no
insight rules and no metrics. No cloud is called."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from .amazon_monitor_support import add_monitor_keys, code_of, full_key, limited_key, monitoring
from .conftest import Aws


@pytest.fixture
async def mon(aws: Aws, cloud: FastAPI) -> Aws:
    await add_monitor_keys(cloud)
    return full_key(aws)


def answer(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def refused_as(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert code_of(response) == code


def minutes_ago(minutes: float) -> float:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).timestamp()


def window() -> dict[str, float]:
    now = datetime.now(UTC)
    return {"StartTime": (now - timedelta(minutes=10)).timestamp(), "EndTime": now.timestamp()}


def query(query_id: str, metric: str, stat: str = "Sum") -> dict[str, Any]:
    stat_body = {"Metric": {"Namespace": "App", "MetricName": metric}, "Period": 60, "Stat": stat}
    return {"Id": query_id, "MetricStat": stat_body}


# PutMetricData.


async def test_put_metric_data_takes_values_with_or_without_counts(mon: Aws) -> None:
    at = minutes_ago(5)
    answer(
        await monitoring(
            mon,
            "PutMetricData",
            Namespace="App",
            MetricData=[{"MetricName": "Latency", "Timestamp": at, "Values": [1.0, 2.0, 3.0]}],
        )
    )
    stats = answer(
        await monitoring(
            mon,
            "GetMetricStatistics",
            Namespace="App",
            MetricName="Latency",
            Period=60,
            Statistics=["SampleCount", "Sum", "Maximum"],
            **window(),
        )
    )
    [point] = stats["Datapoints"]
    assert point["SampleCount"] == 3.0
    assert point["Sum"] == 6.0
    assert point["Maximum"] == 3.0
    answer(
        await monitoring(
            mon,
            "PutMetricData",
            Namespace="App",
            MetricData=[
                {
                    "MetricName": "Weighted",
                    "Timestamp": at,
                    "Values": [1.0, 5.0],
                    "Counts": [2.0, 0.0],
                }
            ],
        )
    )
    weighted = answer(
        await monitoring(
            mon,
            "GetMetricStatistics",
            Namespace="App",
            MetricName="Weighted",
            Period=60,
            Statistics=["SampleCount", "Sum", "Maximum"],
            **window(),
        )
    )
    [row] = weighted["Datapoints"]
    assert row["SampleCount"] == 2.0
    assert row["Sum"] == 2.0
    assert row["Maximum"] == 5.0


@pytest.mark.parametrize(
    "datum",
    [
        {"Value": 1.0},
        {"MetricName": "Bad", "Values": [1.0, 2.0], "Counts": [1.0, -1.0]},
        {"MetricName": "Bad", "Value": 1.0, "Dimensions": [{"Name": 1, "Value": "v"}]},
        {
            "MetricName": "Bad",
            "Value": 1.0,
            "Dimensions": [{"Name": f"d{index}", "Value": "v"} for index in range(31)],
        },
    ],
)
async def test_put_metric_data_refuses_a_bad_datum(mon: Aws, datum: dict[str, Any]) -> None:
    refused_as(
        await monitoring(mon, "PutMetricData", Namespace="App", MetricData=[datum]),
        400,
        "InvalidParameterValueException",
    )


# GetMetricStatistics.


async def test_get_metric_statistics_gives_percentiles_as_extended_statistics(mon: Aws) -> None:
    answer(
        await monitoring(
            mon,
            "PutMetricData",
            Namespace="App",
            MetricData=[
                {
                    "MetricName": "Spread",
                    "Timestamp": minutes_ago(5),
                    "Values": [10.0, 20.0, 30.0, 40.0],
                }
            ],
        )
    )
    stats = answer(
        await monitoring(
            mon,
            "GetMetricStatistics",
            Namespace="App",
            MetricName="Spread",
            Period=60,
            ExtendedStatistics=["p50", "p100"],
            **window(),
        )
    )
    [point] = stats["Datapoints"]
    assert point["ExtendedStatistics"] == {"p50": 20.0, "p100": 40.0}
    assert "Sum" not in point


# GetMetricData.


async def test_get_metric_data_pages_its_datapoints_against_the_call_limit(mon: Aws) -> None:
    points = [{"MetricName": "Pages", "Timestamp": minutes_ago(m), "Value": 1.0} for m in (3, 2, 1)]
    answer(await monitoring(mon, "PutMetricData", Namespace="App", MetricData=points))
    out = answer(
        await monitoring(
            mon,
            "GetMetricData",
            MetricDataQueries=[query("q1", "Pages"), query("q2", "Pages")],
            MaxDatapoints=3,
            **window(),
        )
    )
    results = {row["Id"]: row for row in out["MetricDataResults"]}
    assert results["q1"]["StatusCode"] == "Complete"
    assert len(results["q1"]["Values"]) == 3
    assert results["q2"]["StatusCode"] == "PartialData"
    assert results["q2"]["Values"] == []
    ascending = answer(
        await monitoring(
            mon,
            "GetMetricData",
            MetricDataQueries=[query("q1", "Pages")],
            ScanBy="TimestampAscending",
            **window(),
        )
    )
    stamps = ascending["MetricDataResults"][0]["Timestamps"]
    assert stamps == sorted(stamps)


@pytest.mark.parametrize(
    "bad",
    [
        {"MetricStat": {"Metric": {"Namespace": "App", "MetricName": "Pages"}, "Stat": "Sum"}},
        {
            "Id": "q1",
            "MetricStat": {"Metric": {"Namespace": "App", "MetricName": "Pages"}, "Period": 60},
        },
    ],
)
async def test_get_metric_data_refuses_a_query_without_its_parts(mon: Aws, bad: Any) -> None:
    refused_as(
        await monitoring(mon, "GetMetricData", MetricDataQueries=[bad], **window()),
        400,
        "InvalidParameterValueException",
    )


async def test_get_metric_data_refuses_a_window_that_ends_before_it_starts(mon: Aws) -> None:
    now = datetime.now(UTC).timestamp()
    refused_as(
        await monitoring(
            mon,
            "GetMetricData",
            MetricDataQueries=[query("q1", "Pages")],
            StartTime=now,
            EndTime=now - 60,
        ),
        400,
        "InvalidParameterValueException",
    )


# ListMetrics.


async def test_list_metrics_filters_by_namespace_name_and_dimension(mon: Aws, aws: Aws) -> None:
    answer(
        await monitoring(
            mon,
            "PutMetricData",
            Namespace="App",
            MetricData=[
                {
                    "MetricName": "Errors",
                    "Value": 1.0,
                    "Dimensions": [{"Name": "Host", "Value": "a"}],
                },
                {"MetricName": "Hits", "Value": 1.0},
            ],
        )
    )

    def names(out: dict[str, Any]) -> list[str]:
        return [metric["MetricName"] for metric in out["Metrics"]]

    by_name = answer(await monitoring(mon, "ListMetrics", Namespace="App", MetricName="Errors"))
    assert names(by_name) == ["Errors"]
    by_host = answer(
        await monitoring(mon, "ListMetrics", Namespace="App", Dimensions=[{"Name": "Host"}])
    )
    assert names(by_host) == ["Errors"]
    by_region = answer(
        await monitoring(mon, "ListMetrics", Namespace="App", Dimensions=[{"Name": "Region"}])
    )
    assert names(by_region) == []
    refused_as(
        await monitoring(mon, "ListMetrics", Dimensions=["Host"]),
        400,
        "InvalidParameterValueException",
    )
    refused_as(
        await monitoring(
            mon,
            "ListMetrics",
            Dimensions=[{"Name": f"d{index}"} for index in range(31)],
        ),
        400,
        "InvalidParameterValueException",
    )
    none = Aws(aws.http, "test-none", "test-none-secret")
    assert names(answer(await monitoring(none, "ListMetrics"))) == []


# Dashboards and insight rules of a key that has no name to read them with.


async def test_dashboards_and_insight_rules_are_empty_for_a_key_without_a_prefix(
    mon: Aws, aws: Aws
) -> None:
    answer(
        await monitoring(
            mon, "PutDashboard", DashboardName="app-board", DashboardBody='{"widgets": []}'
        )
    )
    none = Aws(aws.http, "test-none", "test-none-secret")
    assert answer(await monitoring(none, "ListDashboards"))["DashboardEntries"] == []
    assert answer(await monitoring(none, "DescribeInsightRules"))["InsightRules"] == []
    listed = answer(await monitoring(mon, "ListDashboards", DashboardNamePrefix="app-"))
    assert [entry["DashboardName"] for entry in listed["DashboardEntries"]] == ["app-board"]


async def test_a_dashboard_list_for_another_prefix_is_empty(mon: Aws, aws: Aws) -> None:
    answer(
        await monitoring(
            mon, "PutDashboard", DashboardName="app-board", DashboardBody='{"widgets": []}'
        )
    )
    limited = limited_key(aws)
    listed = answer(await monitoring(limited, "ListDashboards", DashboardNamePrefix="ops"))
    assert listed["DashboardEntries"] == []


async def test_dashboard_names_must_be_text(mon: Aws) -> None:
    refused_as(
        await monitoring(mon, "DeleteDashboards", DashboardNames=[1]),
        400,
        "InvalidParameterValueException",
    )
