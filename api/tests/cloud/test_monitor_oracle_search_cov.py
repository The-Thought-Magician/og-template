"""Oracle's log search through the HTTP door, for the streams it reads, the steps it takes and the
field types it reports. Each test makes its own log group, log and entries in the test database."""

from typing import Any

import pytest

from app.cloud.monitor import oracle_search

from .test_monitor_oracle_http import (
    COMP,
    INGEST,
    SEARCH,
    TENANCY,
    at,
    make_group,
    make_log,
    monitor_api,  # noqa: F401 (the fixture is used by name)
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

FIRST = "6f3c1c0e-3f7e-4b7e-9d2a-1f0e9a6b2c21"
SECOND = "6f3c1c0e-3f7e-4b7e-9d2a-1f0e9a6b2c22"


async def seed_app_web(api: Api) -> None:
    """The group `app` with the log `web`: an ERROR entry, then an INFO entry, the later one."""
    group = await make_group(api, "app")
    log = await make_log(api, group["id"])
    batch = {
        "specversion": "1.0",
        "logEntryBatches": [
            {
                "entries": [
                    {"data": "ERROR disk full", "id": FIRST, "time": at(-3)},
                    {"data": "INFO ok", "id": SECOND, "time": at(-2)},
                ],
                "source": "host1",
                "type": "app.logs",
                "defaultlogentrytime": at(-1),
            }
        ],
    }
    pushed = await api.send("POST", f"{INGEST}/logs/{log['id']}/actions/push", batch)
    assert pushed.status_code == 200


def window(text: str, **extra: Any) -> dict[str, Any]:
    """A search body over the last hour, with the given query text."""
    return {"timeStart": at(-60), "timeEnd": at(5), "searchQuery": text} | extra


async def test_a_stream_of_only_a_compartment_searches_every_log_in_it(monitor_api: Api) -> None:
    await seed_app_web(monitor_api)
    found = await monitor_api.send("POST", f"{SEARCH}/search", window(f'search "{COMP}"'))
    assert found.status_code == 200
    contents = [item["data"]["logContent"] for item in found.json()["results"]]
    assert contents == ["ERROR disk full", "INFO ok"]


async def test_a_stream_of_the_root_compartment_by_tenancy_ocid_is_searched(
    monitor_api: Api,
) -> None:
    group = await make_group(monitor_api, "root", TENANCY)
    log = await make_log(monitor_api, group["id"])
    batch = {
        "specversion": "1.0",
        "logEntryBatches": [
            {
                "entries": [{"data": "ERROR at root", "id": FIRST, "time": at(-3)}],
                "source": "host1",
                "type": "app.logs",
                "defaultlogentrytime": at(-2),
            }
        ],
    }
    pushed = await monitor_api.send("POST", f"{INGEST}/logs/{log['id']}/actions/push", batch)
    assert pushed.status_code == 200
    found = await monitor_api.send("POST", f"{SEARCH}/search", window(f'search "{TENANCY}"'))
    assert found.status_code == 200
    assert [item["data"]["logContent"] for item in found.json()["results"]] == ["ERROR at root"]


async def test_a_stream_with_a_log_name_searches_only_that_log(monitor_api: Api) -> None:
    await seed_app_web(monitor_api)
    named = window(f"search \"{COMP}/app/web\" | where logContent = '*ERROR*'")
    found = await monitor_api.send("POST", f"{SEARCH}/search", named)
    assert [item["data"]["logContent"] for item in found.json()["results"]] == ["ERROR disk full"]
    other = window(f'search "{COMP}/app/nolog"')
    assert (await monitor_api.send("POST", f"{SEARCH}/search", other)).status_code == 404


async def test_an_unfiltered_search_returns_every_entry_in_time_order(monitor_api: Api) -> None:
    await seed_app_web(monitor_api)
    found = await monitor_api.send("POST", f"{SEARCH}/search", window(f'search "{COMP}/app"'))
    body = found.json()
    assert body["summary"] == {"resultCount": 2, "fieldCount": 0}
    assert [item["data"]["id"] for item in body["results"]] == [FIRST, SECOND]


async def test_field_types_are_reported_for_each_kind_of_value(monitor_api: Api) -> None:
    await seed_app_web(monitor_api)
    shaped = window(
        f'search "{COMP}/app" | select true as flag, 5 as n, [1, 2] as xs, oracle as place, '
        "logContent as text",
        isReturnFieldInfo=True,
    )
    found = await monitor_api.send("POST", f"{SEARCH}/search", shaped)
    body = found.json()
    assert body["results"][0]["data"]["flag"] is True
    assert body["results"][0]["data"]["n"] == 5
    assert body["results"][0]["data"]["xs"] == [1, 2]
    assert body["fields"] == [
        {"fieldName": "flag", "fieldType": "BOOLEAN"},
        {"fieldName": "n", "fieldType": "NUMBER"},
        {"fieldName": "xs", "fieldType": "ARRAY"},
        {"fieldName": "place", "fieldType": "UNKNOWN_ENUM_VALUE"},
        {"fieldName": "text", "fieldType": "STRING"},
    ]
    assert body["summary"] == {"resultCount": 2, "fieldCount": 5}


async def test_field_info_is_left_out_unless_asked(monitor_api: Api) -> None:
    await seed_app_web(monitor_api)
    found = await monitor_api.send("POST", f"{SEARCH}/search", window(f'search "{COMP}/app"'))
    assert "fields" not in found.json()
    assert found.json()["summary"]["fieldCount"] == 0


async def test_a_search_without_query_text_is_refused(monitor_api: Api) -> None:
    await seed_app_web(monitor_api)
    body = {"timeStart": at(-60), "timeEnd": at(5)}
    assert (await monitor_api.send("POST", f"{SEARCH}/search", body)).status_code == 400
    numbered = window("x") | {"searchQuery": 7}
    assert (await monitor_api.send("POST", f"{SEARCH}/search", numbered)).status_code == 400


async def test_a_search_larger_than_one_step_reads_on_and_returns_every_row(
    monitor_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    await seed_app_web(monitor_api)
    # One kept entry per step, so the two entries need two steps.
    monkeypatch.setattr(oracle_search, "CAP", 1)
    found = await monitor_api.send(
        "POST", f"{SEARCH}/search", window(f"search \"{COMP}/app\" | where logContent = '*'")
    )
    assert [item["data"]["id"] for item in found.json()["results"]] == [FIRST, SECOND]
    assert found.json()["summary"]["resultCount"] == 2
