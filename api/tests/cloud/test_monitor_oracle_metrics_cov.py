"""Oracle's metric writes and listings through the HTTP door: each refused stream is listed with the
reason it was refused, and a listing shows only the metrics the key may use. Each test writes its
own metrics in the test database."""

from typing import Any

import pytest

from .test_monitor_oracle_http import (
    COMP,
    MONITOR_PATH,
    at,
    limited_monitor_api,  # noqa: F401 (the fixture is used by name)
    monitor_api,  # noqa: F401 (the fixture is used by name)
    stream,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

WRITE = f"{MONITOR_PATH}/metrics"
LIST = f"{MONITOR_PATH}/metrics/actions/listMetrics"


async def refused_reason(api: Api, bad: object) -> str:
    """Writes one good stream and one bad one; returns the reason the bad one is listed with."""
    reply = await api.send("POST", WRITE, {"metricData": [stream(5), bad]})
    assert reply.status_code == 200
    assert reply.json()["failedMetricsCount"] == 1
    reason: str = reply.json()["failedMetrics"][0]["message"]
    return reason


@pytest.mark.parametrize(
    ("bad", "reason"),
    [
        ("x", "Each metric must be an object."),
        (stream(1, namespace="oracle_x"), "A namespace starts with a letter"),
        (stream(1, name="1cpu"), "A metric name starts with a letter"),
        (
            stream(1, compartmentId="ocid1.user.oc1..x"),
            "compartmentId must be a compartment OCID.",
        ),
        (stream(1, resourceGroup=5), "resourceGroup must be a text."),
        (stream(1, dimensions={}), "dimensions must be 1 to 20 named values."),
        (stream(1, dimensions={"host": ""}), "A dimension value is a text of 1 to 512 characters."),
        (stream(1, metadata="x"), "metadata must be an object."),
        (stream(1, metadata={"team": 5}), "A metadata key and value are texts of up to 256"),
        (stream(1, datapoints=[]), "A metric needs at least one datapoint."),
        (stream(1, datapoints=["x"]), "Each datapoint must be an object."),
        (stream(1, datapoints=[{"timestamp": at(-1), "value": "x"}]), "A datapoint value must be"),
        (stream(1, datapoints=[{"timestamp": at(-1), "value": True}]), "A datapoint value must be"),
        (
            stream(1, datapoints=[{"timestamp": at(-1), "value": 1, "count": 0}]),
            "A datapoint count must be a whole number above zero.",
        ),
    ],
)
async def test_a_refused_stream_is_listed_with_its_reason(
    monitor_api: Api, bad: Any, reason: str
) -> None:
    assert (await refused_reason(monitor_api, bad)).startswith(reason)


async def test_a_stream_of_the_root_compartment_by_tenancy_ocid_is_written(
    monitor_api: Api,
) -> None:
    good = stream(3, compartmentId="ocid1.tenancy.oc1..x")
    reply = await monitor_api.send("POST", WRITE, {"metricData": [good]})
    assert reply.status_code == 200
    assert reply.json()["failedMetricsCount"] == 0


async def test_a_stream_with_metadata_and_a_count_is_written(monitor_api: Api) -> None:
    good = stream(
        3,
        metadata={"team": "db"},
        datapoints=[{"timestamp": at(-1), "value": 3, "count": 4}],
    )
    reply = await monitor_api.send("POST", WRITE, {"metricData": [good]})
    assert reply.status_code == 200
    assert reply.json()["failedMetricsCount"] == 0


async def test_a_listing_filters_by_dimension_and_hides_names_the_key_may_not_use(
    monitor_api: Api, limited_monitor_api: Api
) -> None:
    written = await monitor_api.send("POST", WRITE, {"metricData": [stream(5)]})
    assert written.status_code == 200
    listed = await monitor_api.send("POST", LIST, {}, query=f"compartmentId={COMP}")
    assert [item["name"] for item in listed.json()] == ["cpu"]
    other_host = {"dimensionFilters": {"host": "h9"}}
    missed = await monitor_api.send("POST", LIST, other_host, query=f"compartmentId={COMP}")
    assert missed.json() == []
    same_host = {"dimensionFilters": {"host": "h1"}}
    found = await monitor_api.send("POST", LIST, same_host, query=f"compartmentId={COMP}")
    assert [item["name"] for item in found.json()] == ["cpu"]
    hidden = await limited_monitor_api.send("POST", LIST, {}, query=f"compartmentId={COMP}")
    assert hidden.json() == []


async def test_a_limited_key_cannot_write_a_namespace_it_may_not_use(
    monitor_api: Api, limited_monitor_api: Api
) -> None:
    refused = await limited_monitor_api.send(
        "POST", WRITE, {"metricData": [stream(1)], "batchAtomicity": "ATOMIC"}
    )
    assert refused.status_code == 404
    assert (await monitor_api.send("POST", LIST, {}, query=f"compartmentId={COMP}")).json() == []
