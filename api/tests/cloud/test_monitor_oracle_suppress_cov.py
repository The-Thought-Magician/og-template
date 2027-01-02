"""Oracle's alarm suppressions through the HTTP door: which suppression a removal ends, and which
ones an alarm's history lists, for a full key and for a key that may use only `app-` names. Each
test makes its own alarms and suppressions in the test database."""

from typing import Any

from fastapi import FastAPI

from app.models import CloudTopic

from .test_monitor_oracle_http import (
    MONITOR_PATH,
    TENANCY,
    at,
    limited_monitor_api,  # noqa: F401 (the fixture is used by name)
    make_alarm,
    monitor_api,  # noqa: F401 (the fixture is used by name)
    seed_topic,
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

APP_TOPIC = "ocid1.onstopic.oc1..apppages"


async def seed_app_topic(app: FastAPI) -> None:
    """A Notifications topic named `app-pages`, for a key that may use `app-` names."""
    async with app.state.sessions.begin() as session:
        session.add(
            CloudTopic(
                cloud="oracle", scope=TENANCY, name="app-pages", settings={"ocid": APP_TOPIC}
            )
        )


async def suppress(api: Api, alarm_id: str, name: str, start: str, end: str) -> str:
    """A suppression of the alarm, from `start` to `end`; returns its id."""
    body = {
        "alarmId": alarm_id,
        "displayName": name,
        "timeSuppressFrom": start,
        "timeSuppressUntil": end,
    }
    made = await api.send("POST", f"{MONITOR_PATH}/alarmSuppressions", body)
    assert made.status_code == 200
    found: str = made.json()["id"]
    return found


async def remove(api: Api, alarm_id: str, body: dict[str, Any]) -> int:
    reply = await api.send(
        "POST", f"{MONITOR_PATH}/alarms/{alarm_id}/actions/removeSuppression", body
    )
    return reply.status_code


async def history(api: Api, alarm_id: str, body: dict[str, Any]) -> list[dict[str, Any]]:
    reply = await api.send(
        "POST",
        f"{MONITOR_PATH}/alarms/{alarm_id}/actions/summarizeAlarmSuppressionHistory",
        body,
    )
    assert reply.status_code == 200
    found: list[dict[str, Any]] = reply.json()
    return found


async def test_removing_without_a_name_leaves_a_suppression_the_key_may_not_use(
    monitor_api: Api, limited_monitor_api: Api, oracle_app: FastAPI
) -> None:
    await seed_topic(oracle_app)
    await seed_app_topic(oracle_app)
    alarm = await make_alarm(limited_monitor_api, name="app-hot", destinations=[APP_TOPIC])
    kept = await suppress(monitor_api, alarm["id"], "team-x", at(-10), at(60))
    assert await remove(limited_monitor_api, alarm["id"], {}) == 200
    assert (
        await monitor_api.send("GET", f"{MONITOR_PATH}/alarmSuppressions/{kept}")
    ).status_code == 200


async def test_removing_by_name_ends_only_that_suppression(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    await seed_topic(oracle_app)
    alarm = await make_alarm(monitor_api)
    first = await suppress(monitor_api, alarm["id"], "deploy", at(-10), at(60))
    second = await suppress(monitor_api, alarm["id"], "again", at(-1), at(30))
    assert await remove(monitor_api, alarm["id"], {"alarmSuppressionId": first}) == 200
    gone = await monitor_api.send("GET", f"{MONITOR_PATH}/alarmSuppressions/{first}")
    assert gone.status_code == 404
    left = await monitor_api.send("GET", f"{MONITOR_PATH}/alarmSuppressions/{second}")
    assert left.status_code == 200


async def test_removing_without_a_name_ends_only_the_suppressions_covering_now(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    await seed_topic(oracle_app)
    alarm = await make_alarm(monitor_api)
    covering = await suppress(monitor_api, alarm["id"], "now", at(-10), at(30))
    later = await suppress(monitor_api, alarm["id"], "later", at(30), at(90))
    assert await remove(monitor_api, alarm["id"], {}) == 200
    now_reply = await monitor_api.send("GET", f"{MONITOR_PATH}/alarmSuppressions/{covering}")
    assert now_reply.status_code == 404
    later_reply = await monitor_api.send("GET", f"{MONITOR_PATH}/alarmSuppressions/{later}")
    assert later_reply.status_code == 200


async def test_history_lists_only_the_suppressions_of_its_own_alarm(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    await seed_topic(oracle_app)
    first_alarm = await make_alarm(monitor_api, name="hot")
    second_alarm = await make_alarm(monitor_api, name="cold")
    mine = await suppress(monitor_api, second_alarm["id"], "deploy", at(-10), at(60))
    assert await history(monitor_api, first_alarm["id"], {}) == []
    listed = await history(monitor_api, second_alarm["id"], {})
    assert [item["alarmSuppressionId"] for item in listed] == [mine]


async def test_history_hides_a_suppression_the_key_may_not_use(
    monitor_api: Api, limited_monitor_api: Api, oracle_app: FastAPI
) -> None:
    await seed_topic(oracle_app)
    await seed_app_topic(oracle_app)
    alarm = await make_alarm(limited_monitor_api, name="app-hot", destinations=[APP_TOPIC])
    await suppress(monitor_api, alarm["id"], "team-x", at(-10), at(60))
    assert await history(limited_monitor_api, alarm["id"], {}) == []
    full = await history(monitor_api, alarm["id"], {})
    assert len(full) == 1


async def test_history_keeps_the_suppressions_that_overlap_the_window(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    await seed_topic(oracle_app)
    alarm = await make_alarm(monitor_api)
    old = await suppress(monitor_api, alarm["id"], "old", at(-120), at(-60))
    recent = await suppress(monitor_api, alarm["id"], "recent", at(-10), at(60))
    everything = await history(monitor_api, alarm["id"], {})
    assert [item["alarmSuppressionId"] for item in everything] == [old, recent]
    from_now = await history(monitor_api, alarm["id"], {"timeStart": at(-30)})
    assert [item["alarmSuppressionId"] for item in from_now] == [recent]
    until_then = await history(monitor_api, alarm["id"], {"timeEnd": at(-30)})
    assert [item["alarmSuppressionId"] for item in until_then] == [old]
