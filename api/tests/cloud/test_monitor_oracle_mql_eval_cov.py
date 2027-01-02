"""Oracle's metric summaries through the HTTP door, for each statistic, filter, grouping and
resolution, and the flags of a compound query, which no door reaches. Each test writes its own
metrics in the test database."""

from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import FastAPI

from app.cloud.monitor import oracle_mql as mql
from app.cloud.monitor import oracle_mql_eval as summary
from app.cloud.monitor.budget import Budget

from .test_monitor_oracle_http import (
    COMP,
    MONITOR_PATH,
    at,
    monitor_api,  # noqa: F401 (the fixture is used by name)
    stream,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

SUMMARY = f"{MONITOR_PATH}/metrics/actions/summarizeMetricsData"


def body(query: str, resolution: str = "1h", **extra: Any) -> dict[str, Any]:
    """A summary of `query` over the last two hours, at one resolution, with the extra fields."""
    base = {
        "namespace": "app_stats",
        "query": query,
        "startTime": at(-120),
        "endTime": at(5),
        "resolution": resolution,
    }
    return base | extra


async def summarize(
    api: Api, query: str, resolution: str = "1h", *, subtree: bool = False
) -> list[Any]:
    """The summary of a query; `subtree` asks for the compartment's sub-compartments as well."""
    flag = "&compartmentIdInSubtree=true" if subtree else ""
    reply = await api.send(
        "POST", SUMMARY, body(query, resolution), query=f"compartmentId={COMP}{flag}"
    )
    assert reply.status_code == 200, reply.text
    found: list[Any] = reply.json()
    return found


def values_of(series: list[Any]) -> list[float]:
    """The values of the one series a summary gives, in time order."""
    assert len(series) == 1
    return [point["value"] for point in series[0]["aggregatedDatapoints"]]


async def write_points(api: Api) -> None:
    """cpu on host h1 at 2, 4, 1 and 3 (one hour bucket), cpu on h2 at 10, and mem on h1 at 1."""
    cpu_h1 = stream(
        2,
        dimensions={"host": "h1"},
        datapoints=[
            {"timestamp": at(-50), "value": 2},
            {"timestamp": at(-40), "value": 4},
            {"timestamp": at(-30), "value": 1},
            {"timestamp": at(-20), "value": 3},
        ],
    )
    cpu_h2 = stream(10, dimensions={"host": "h2"}, datapoints=[{"timestamp": at(-30), "value": 10}])
    mem_h1 = stream(
        1, name="mem", dimensions={"host": "h1"}, datapoints=[{"timestamp": at(-30), "value": 1}]
    )
    written = await api.send(
        "POST", f"{MONITOR_PATH}/metrics", {"metricData": [cpu_h1, cpu_h2, mem_h1]}
    )
    assert written.status_code == 200
    assert written.json()["failedMetricsCount"] == 0


async def test_the_statistics_of_a_period_are_taken_in_order(monitor_api: Api) -> None:
    await write_points(monitor_api)
    host = '{host = "h1"}'
    assert values_of(await summarize(monitor_api, f"cpu[1h]{host}.first()")) == [2.0]
    assert values_of(await summarize(monitor_api, f"cpu[1h]{host}.last()")) == [3.0]
    # Rises are 4 - 2 and 3 - 1; the fall from 4 to 1 adds nothing.
    assert values_of(await summarize(monitor_api, f"cpu[1h]{host}.increment()")) == [4.0]
    rate = values_of(await summarize(monitor_api, f"cpu[1h]{host}.rate()"))
    assert rate == [4.0 / 3600]
    middle = values_of(await summarize(monitor_api, f"cpu[1h]{host}.percentile(0.5)"))
    assert 1.0 <= middle[0] <= 4.0


async def test_a_group_by_gives_one_series_per_value_and_a_filter_drops_the_rest(
    monitor_api: Api,
) -> None:
    await write_points(monitor_api)
    grouped = await summarize(monitor_api, "cpu[1h].groupBy(host).max()")
    by_host = {
        item["dimensions"]["host"]: item["aggregatedDatapoints"][0]["value"] for item in grouped
    }
    assert by_host == {"h1": 4.0, "h2": 10.0}
    one = await summarize(monitor_api, 'cpu[1h]{host =~ "h1|h9"}.max()')
    assert values_of(one) == [4.0]
    wildcard = await summarize(monitor_api, 'cpu[1h]{host =~ "h*"}.groupBy(host).max()')
    assert len(wildcard) == 2
    missing = await summarize(monitor_api, 'cpu[1h]{zone = "a"}.mean()')
    assert missing == []
    missing_glob = await summarize(monitor_api, 'cpu[1h]{zone =~ "a*"}.mean()')
    assert missing_glob == []


async def test_a_subtree_summary_reads_the_compartment_as_well(monitor_api: Api) -> None:
    await write_points(monitor_api)
    plain = await summarize(monitor_api, 'cpu[1h]{host = "h1"}.mean()')
    subtree = await summarize(monitor_api, 'cpu[1h]{host = "h1"}.mean()', subtree=True)
    assert subtree == plain
    assert values_of(subtree) == [2.5]


async def test_an_absent_statistic_reads_one_for_each_period_with_no_point(
    monitor_api: Api,
) -> None:
    await write_points(monitor_api)
    # Points sit in the middle hour only. The hour before has none, and the hour after has none
    # inside the five minutes before its end.
    values = values_of(await summarize(monitor_api, 'cpu[1h]{host = "h1"}.absent(5m)'))
    assert values == [1.0, 0.0, 1.0]


async def test_a_text_predicate_is_never_met_by_a_number(monitor_api: Api) -> None:
    await write_points(monitor_api)
    assert await summarize(monitor_api, 'cpu[1h]{host = "h1"}.mean() == "x"') == []


async def test_a_daily_and_an_hourly_resolution_name_their_datapoints(monitor_api: Api) -> None:
    await write_points(monitor_api)
    daily = await summarize(monitor_api, 'cpu[1d]{host = "h1"}.mean()', resolution="1d")
    assert daily[0]["resolution"] == "1d"
    hourly = await summarize(monitor_api, 'cpu[1h]{host = "h1"}.mean()', resolution="1h")
    assert hourly[0]["resolution"] == "1h"
    assert values_of(hourly) == [2.5]


async def test_a_series_with_no_flagged_point_is_left_out(monitor_api: Api) -> None:
    await write_points(monitor_api)
    above = await summarize(monitor_api, "cpu[1h].groupBy(host).mean() > 5")
    assert [item["dimensions"]["host"] for item in above] == ["h2"]


async def test_the_flags_of_a_compound_query_follow_and_and_or(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    await write_points(monitor_api)
    now = datetime.now(UTC)
    selector = summary.Selector(COMP, None, False)

    async def slot_of(text: str) -> bool | None:
        """The flag of the second hour, the one with the points, for the one series of a query."""
        node = mql.parse(text)
        async with oracle_app.state.sessions.begin() as session:
            series = await summary.flags(
                session, selector, "app_stats", node, now - timedelta(hours=2), now, 3600, Budget()
            )
        assert len(series) == 1
        return list(series.values())[0][1][1]

    # cpu on h1 is 4 at most: above 2 is met, above 10 is not; mem on h1 is 1, so above 2 is not.
    assert (
        await slot_of('cpu[1h]{host = "h1"}.max() > 2 && mem[1h]{host = "h1"}.max() > 2') is False
    )
    assert await slot_of('cpu[1h]{host = "h1"}.max() > 2 || mem[1h]{host = "h1"}.max() > 2') is True
    assert await slot_of('cpu[1h]{host = "h1"}.max() > 2 && cpu[1h]{host = "h1"}.max() > 1') is True
    assert (
        await slot_of('cpu[1h]{host = "h1"}.max() > 10 || mem[1h]{host = "h1"}.max() > 2') is False
    )
    # disk has no points, so its side is unknown: that settles `||` but not `&&`.
    assert await slot_of('cpu[1h]{host = "h1"}.max() > 2 && disk[1h].max() > 2') is None
    assert await slot_of('cpu[1h]{host = "h1"}.max() > 2 || disk[1h].max() > 2') is True
    assert await slot_of('disk[1h].max() > 2 || mem[1h]{host = "h1"}.max() > 2') is None
