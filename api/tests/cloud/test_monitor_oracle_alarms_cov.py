"""Oracle's alarms: the refusals of a body that names the wrong field, the suppression written on an
alarm, the override rules, the lists and their filters, sorting and paging, and the evaluation of
an alarm with no data, a disabled one, one with override rules, one whose topic is gone, and one
that another alarm's or a later suppression does not cover. The calls go through the door where a
request can make them, and the evaluation is the one the background loop calls (evaluate_due) at a
fixed time. No cloud is called, and the background loop is not started."""

from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from sqlalchemy import delete, select

from app import config
from app.cloud.auth import Caller
from app.cloud.call import Call, Request
from app.cloud.monitor import alarms, oracle_alarms, oracle_metrics, oracle_suppress
from app.cloud.monitor.alarms import State
from app.cloud.monitor.common import Reply
from app.cloud.topics.oracle_shape import Req, stamp
from app.models import CloudAlarm, CloudAlarmHistory, CloudTopic

from .test_monitor_oracle_http import monitor_api  # noqa: F401 (the fixture is used by name)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)

TENANCY = "ocid1.tenancy.oc1..aaa"
COMP = "ocid1.compartment.oc1..comp"
OTHER = "ocid1.compartment.oc1..other"
TOPIC = "ocid1.onstopic.oc1..pages"
NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
HOT = 'cpu[1m]{host = "h1"}.mean() > 2'
ALARMS = "/20180401/alarms"


class EveryName(Caller):
    """A key that may use every name, as a key made with an empty monitor prefix may."""

    def __init__(self) -> None:
        super().__init__(f"{TENANCY}/user/fingerprint", "", "", "oracle", monitor_prefix="")


def req_of(
    session: Any,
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


def body_of(name: str, **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "displayName": name,
        "compartmentId": COMP,
        "metricCompartmentId": COMP,
        "namespace": "app_stats",
        "query": HOT,
        "severity": "WARNING",
        "destinations": [TOPIC],
        "isEnabled": True,
    }
    return base | changes


def metrics_body(value: float) -> dict[str, Any]:
    stream = {
        "namespace": "app_stats",
        "name": "cpu",
        "compartmentId": COMP,
        "dimensions": {"host": "h1"},
        "datapoints": [{"timestamp": "2027-01-01T11:59:30Z", "value": value}],
    }
    return {"metricData": [stream], "batchAtomicity": "NON_ATOMIC"}


async def seed_topic(app: FastAPI) -> None:
    """A Notifications topic of this tenancy, named `pages`, that an alarm may send to."""
    async with app.state.sessions.begin() as session:
        session.add(
            CloudTopic(cloud="oracle", scope=TENANCY, name="pages", settings={"ocid": TOPIC})
        )


async def post(app: FastAPI, settings: config.Settings, value: float) -> None:
    async with app.state.sessions.begin() as session:
        await oracle_metrics.post_data(req_of(session, settings, body=metrics_body(value)))


async def make(app: FastAPI, settings: config.Settings, name: str, **changes: Any) -> str:
    async with app.state.sessions.begin() as session:
        view = await oracle_alarms.create_alarm(
            req_of(session, settings, body=body_of(name, **changes))
        )
    return str(view["id"])


async def evaluate_now(app: FastAPI, settings: config.Settings) -> None:
    await alarms.evaluate_due(app.state.sessions, settings, NOW)


async def state_of(app: FastAPI, settings: config.Settings, alarm_id: str) -> str:
    async with app.state.sessions.begin() as session:
        row = await oracle_alarms.row_of(req_of(session, settings), alarm_id)
        return str(row.state)


async def history_of(app: FastAPI, settings: config.Settings, alarm_id: str) -> list[Any]:
    async with app.state.sessions.begin() as session:
        reply = await oracle_alarms.alarm_history(
            req_of(session, settings, args={"alarmId": alarm_id})
        )
    assert isinstance(reply, Reply)
    return list(reply.body["entries"])


async def shown(api: Api, query: str) -> list[str]:
    reply = await api.send("GET", ALARMS, query=f"compartmentId={COMP}&{query}")
    assert reply.status_code == 200, reply.text
    return [item["displayName"] for item in reply.json()]


async def test_alarm_refusals_name_the_field_that_is_wrong(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    api = monitor_api
    await seed_topic(oracle_app)
    without_name = body_of("x")
    del without_name["displayName"]
    high = {"ruleName": "HIGH", "query": 'cpu[1m]{host = "h1"}.mean() > 5'}
    refused = [
        (without_name, 400),
        (body_of("x", suppression="soon"), 400),
        (body_of("x", suppression={"timeSuppressUntil": "2027-01-01T13:00:00Z"}), 400),
        (body_of("x", overrides="many"), 400),
        (body_of("x", overrides=[["BASE"]]), 400),
        (body_of("x", overrides=[{"ruleName": f"R{i}"} for i in range(10)]), 400),
        (body_of("x", overrides=[high, high]), 409),
    ]
    for body, status in refused:
        reply = await api.send("POST", ALARMS, body)
        assert reply.status_code == status, (body, reply.text)


async def test_an_alarm_keeps_a_suppression_window_and_clears_it(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    api = monitor_api
    await seed_topic(oracle_app)
    window = {
        "description": "deploy",
        "timeSuppressFrom": "2027-01-01T11:00:00Z",
        "timeSuppressUntil": "2027-01-01T13:00:00Z",
    }
    made = await api.send("POST", ALARMS, body_of("windowed", suppression=window))
    assert made.status_code == 200, made.text
    alarm_id = made.json()["id"]
    assert made.json()["suppression"]["description"] == "deploy"
    assert made.json()["suppression"]["timeSuppressFrom"] == "2027-01-01T11:00:00.000Z"
    refused = await api.send("PUT", f"{ALARMS}/{alarm_id}", {"suppression": "soon"})
    assert refused.status_code == 400
    cleared = await api.send("PUT", f"{ALARMS}/{alarm_id}", {"suppression": None})
    assert cleared.status_code == 200
    assert cleared.json()["suppression"] is None


async def test_override_rules_are_listed_replaced_and_checked(
    monitor_api: Api, oracle_app: FastAPI
) -> None:
    api = monitor_api
    await seed_topic(oracle_app)
    high = {
        "ruleName": "HIGH",
        "query": 'cpu[1m]{host = "h1"}.mean() > 5',
        "severity": "CRITICAL",
        "pendingDuration": "PT5M",
    }
    made = await api.send("POST", ALARMS, body_of("ruled", overrides=[high]))
    assert made.status_code == 200, made.text
    assert [rule["ruleName"] for rule in made.json()["rules"]] == ["BASE", "HIGH"]
    assert made.json()["rules"][1]["severity"] == "CRITICAL"
    assert made.json()["rules"][1]["pendingDuration"] == "PT5M"
    emptied = await api.send("PUT", f"{ALARMS}/{made.json()['id']}", {"overrides": []})
    assert [rule["ruleName"] for rule in emptied.json()["rules"]] == ["BASE"]


async def test_alarm_lists_filter_sort_and_page(monitor_api: Api, oracle_app: FastAPI) -> None:
    api = monitor_api
    await seed_topic(oracle_app)
    for name, comp in (("hot", COMP), ("cold", COMP), ("far", OTHER)):
        made = await api.send(
            "POST", ALARMS, body_of(name, compartmentId=comp, metricCompartmentId=comp)
        )
        assert made.status_code == 200, made.text
    assert await shown(api, "displayName=cold") == ["cold"]
    assert await shown(api, "lifecycleState=ACTIVE&sortBy=DISPLAYNAME") == ["cold", "hot"]
    assert await shown(api, "lifecycleState=DELETED") == []
    assert await shown(api, "sortBy=DISPLAYNAME&sortOrder=desc") == ["hot", "cold"]
    assert await shown(api, "sortBy=DISPLAYNAME&page=1&limit=1") == ["hot"]
    assert (
        await api.send("GET", ALARMS, query=f"compartmentId={COMP}&page=abc")
    ).status_code == 400
    bad_key = await api.send("GET", ALARMS, query=f"compartmentId={COMP}&sortBy=NAME")
    assert bad_key.status_code == 400
    bad_order = await api.send(
        "GET", ALARMS, query=f"compartmentId={COMP}&sortBy=DISPLAYNAME&sortOrder=SIDEWAYS"
    )
    assert bad_order.status_code == 400
    status = await api.send("GET", f"{ALARMS}/status", query=f"compartmentId={COMP}")
    assert sorted({item["displayName"] for item in status.json()}) == ["cold", "hot"]


async def test_a_firing_alarm_writes_its_history(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    await post(oracle_app, cloud_settings, 5)
    alarm_id = await make(oracle_app, cloud_settings, "hot")
    await evaluate_now(oracle_app, cloud_settings)
    assert await state_of(oracle_app, cloud_settings, alarm_id) == "ALARM"
    [entry] = await history_of(oracle_app, cloud_settings, alarm_id)
    assert entry["summary"] == "The alarm state is FIRING"
    assert entry["timestamp"] == stamp(NOW)
    assert entry["timestampTriggered"] == stamp(NOW)


async def test_an_alarm_below_its_threshold_is_ok(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    await post(oracle_app, cloud_settings, 1)
    alarm_id = await make(oracle_app, cloud_settings, "cool")
    await evaluate_now(oracle_app, cloud_settings)
    assert await state_of(oracle_app, cloud_settings, alarm_id) == "OK"
    [entry] = await history_of(oracle_app, cloud_settings, alarm_id)
    assert entry["summary"] == "The alarm state is OK"
    assert entry["timestampTriggered"] is None


async def test_an_alarm_without_data_is_insufficient_and_writes_no_history(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    alarm_id = await make(oracle_app, cloud_settings, "quiet")
    async with oracle_app.state.sessions.begin() as session:
        row = await oracle_alarms.row_of(req_of(session, cloud_settings), alarm_id)
        judged = await oracle_alarms.evaluate(session, row, NOW)
    assert judged.state is State.INSUFFICIENT_DATA
    await evaluate_now(oracle_app, cloud_settings)
    assert await state_of(oracle_app, cloud_settings, alarm_id) == "INSUFFICIENT_DATA"
    assert await history_of(oracle_app, cloud_settings, alarm_id) == []


async def test_a_disabled_alarm_keeps_its_state(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    await post(oracle_app, cloud_settings, 5)
    alarm_id = await make(oracle_app, cloud_settings, "off", isEnabled=False)
    async with oracle_app.state.sessions.begin() as session:
        row = await oracle_alarms.row_of(req_of(session, cloud_settings), alarm_id)
        judged = await oracle_alarms.evaluate(session, row, NOW)
    assert judged.state is None
    assert "disabled" in judged.reason
    await evaluate_now(oracle_app, cloud_settings)
    assert await state_of(oracle_app, cloud_settings, alarm_id) == "INSUFFICIENT_DATA"


async def test_each_override_rule_has_a_state_and_the_worst_decides(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    await post(oracle_app, cloud_settings, 5)
    low = {"ruleName": "LOW", "query": 'cpu[1m]{host = "h1"}.mean() > 10'}
    alarm_id = await make(oracle_app, cloud_settings, "ruled", overrides=[low])
    await evaluate_now(oracle_app, cloud_settings)
    assert await state_of(oracle_app, cloud_settings, alarm_id) == "ALARM"
    async with oracle_app.state.sessions.begin() as session:
        row = await oracle_alarms.row_of(req_of(session, cloud_settings), alarm_id)
        assert row.reason == "1 of 2 rules fire: BASE."
        status = await oracle_alarms.status_list(
            req_of(session, cloud_settings, query={"compartmentId": COMP})
        )
    assert isinstance(status, Reply)
    assert [(item["ruleName"], item["status"]) for item in status.body] == [
        ("BASE", "FIRING"),
        ("LOW", "OK"),
    ]


async def test_a_gone_topic_is_kept_in_the_history_and_the_change_is_kept(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    await post(oracle_app, cloud_settings, 5)
    alarm_id = await make(oracle_app, cloud_settings, "hot")
    async with oracle_app.state.sessions.begin() as session:
        await session.execute(delete(CloudTopic).where(CloudTopic.name == "pages"))
    await evaluate_now(oracle_app, cloud_settings)
    assert await state_of(oracle_app, cloud_settings, alarm_id) == "ALARM"
    async with oracle_app.state.sessions() as session:
        rows = (
            (
                await session.execute(
                    select(CloudAlarmHistory.actions)
                    .join(CloudAlarm, CloudAlarm.id == CloudAlarmHistory.alarm_id)
                    .where(CloudAlarm.cloud == "oracle")
                )
            )
            .scalars()
            .all()
        )
    assert rows[-1][0]["failed"] == "The topic of the alarm action does not exist."


async def test_other_alarms_and_later_suppressions_do_not_suppress(
    oracle_app: FastAPI, cloud_settings: config.Settings
) -> None:
    await seed_topic(oracle_app)
    await post(oracle_app, cloud_settings, 5)
    hot = await make(oracle_app, cloud_settings, "hot")
    cold = await make(oracle_app, cloud_settings, "cold")
    async with oracle_app.state.sessions.begin() as session:
        await oracle_suppress.create_suppression(
            req_of(
                session,
                cloud_settings,
                body={
                    "alarmId": cold,
                    "timeSuppressFrom": "2027-01-01T11:00:00Z",
                    "timeSuppressUntil": "2027-01-01T13:00:00Z",
                },
            )
        )
        await oracle_suppress.create_suppression(
            req_of(
                session,
                cloud_settings,
                body={
                    "alarmId": hot,
                    "timeSuppressFrom": "2027-01-01T13:00:00Z",
                    "timeSuppressUntil": "2027-01-01T14:00:00Z",
                },
            )
        )
    await evaluate_now(oracle_app, cloud_settings)
    assert await state_of(oracle_app, cloud_settings, hot) == "ALARM"
    assert await state_of(oracle_app, cloud_settings, cold) == "INSUFFICIENT_DATA"
