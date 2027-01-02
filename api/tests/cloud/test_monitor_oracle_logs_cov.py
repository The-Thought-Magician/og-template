"""Oracle's log groups, logs and saved searches through the HTTP door: the names that must stay
unique in a compartment or a log group, the moves that carry logs with their group, and the
retention a log keeps. Each test makes its own groups and logs in the test database."""

from .test_monitor_oracle_http import (
    COMP,
    LOGS,
    OTHER_COMP,
    make_group,
    make_log,
    monitor_api,  # noqa: F401 (the fixture is used by name)
)
from .topics_oracle_support import Api, oracle_app  # noqa: F401 (the fixture is used by name)


async def test_a_saved_search_without_a_name_is_refused_as_invalid(monitor_api: Api) -> None:
    reply = await monitor_api.send(
        "POST", f"{LOGS}/logSavedSearches", {"query": 'search "x"', "compartmentId": COMP}
    )
    assert reply.status_code == 400
    assert "name is required" in reply.json()["message"]


async def test_a_log_group_is_not_renamed_onto_a_name_its_compartment_has(monitor_api: Api) -> None:
    api = monitor_api
    await make_group(api, "app")
    other = await make_group(api, "other")
    clash = await api.send("PUT", f"{LOGS}/logGroups/{other['id']}", {"displayName": "app"})
    assert clash.status_code == 409
    assert clash.json()["code"] == "IncorrectState"
    kept = await api.send("PUT", f"{LOGS}/logGroups/{other['id']}", {"displayName": "other"})
    assert kept.status_code == 200
    assert kept.json()["displayName"] == "other"


async def test_a_group_update_without_a_description_keeps_the_description(
    monitor_api: Api,
) -> None:
    api = monitor_api
    group = await make_group(api, "app")
    await api.send("PUT", f"{LOGS}/logGroups/{group['id']}", {"description": "web logs"})
    renamed = await api.send("PUT", f"{LOGS}/logGroups/{group['id']}", {"displayName": "app2"})
    assert renamed.json()["displayName"] == "app2"
    assert renamed.json()["description"] == "web logs"


async def test_a_log_group_cannot_move_to_a_compartment_that_already_has_its_name(
    monitor_api: Api,
) -> None:
    api = monitor_api
    await make_group(api, "app", OTHER_COMP)
    mover = await make_group(api, "app")
    clash = await api.send(
        "POST",
        f"{LOGS}/logGroups/{mover['id']}/actions/changeCompartment",
        {"compartmentId": OTHER_COMP},
    )
    assert clash.status_code == 409
    assert clash.json()["code"] == "IncorrectState"


async def test_moving_a_log_group_moves_its_logs_into_the_same_compartment(
    monitor_api: Api,
) -> None:
    api = monitor_api
    group = await make_group(api, "app")
    log = await make_log(api, group["id"])
    moved = await api.send(
        "POST",
        f"{LOGS}/logGroups/{group['id']}/actions/changeCompartment",
        {"compartmentId": OTHER_COMP},
    )
    assert moved.status_code == 200
    got = await api.send("GET", f"{LOGS}/logGroups/{group['id']}/logs/{log['id']}")
    assert got.json()["compartmentId"] == OTHER_COMP


async def test_a_log_cannot_be_created_with_a_name_its_group_already_has(monitor_api: Api) -> None:
    api = monitor_api
    group = await make_group(api, "app")
    await make_log(api, group["id"], "web")
    clash = await api.send(
        "POST",
        f"{LOGS}/logGroups/{group['id']}/logs",
        {"displayName": "web", "logType": "CUSTOM"},
    )
    assert clash.status_code == 409
    assert clash.json()["code"] == "IncorrectState"


async def test_a_log_is_not_renamed_onto_a_sibling_name_but_keeps_its_own(monitor_api: Api) -> None:
    api = monitor_api
    group = await make_group(api, "app")
    web = await make_log(api, group["id"], "web")
    await make_log(api, group["id"], "api")
    path = f"{LOGS}/logGroups/{group['id']}/logs/{web['id']}"
    clash = await api.send("PUT", path, {"displayName": "api"})
    assert clash.status_code == 409
    same = await api.send("PUT", path, {"displayName": "web"})
    assert same.status_code == 200
    assert same.json()["displayName"] == "web"


async def test_a_log_update_sets_its_retention_and_a_read_shows_the_same_days(
    monitor_api: Api,
) -> None:
    api = monitor_api
    group = await make_group(api, "app")
    log = await make_log(api, group["id"])
    path = f"{LOGS}/logGroups/{group['id']}/logs/{log['id']}"
    updated = await api.send("PUT", path, {"retentionDuration": 90})
    assert updated.status_code == 200
    assert updated.json()["retentionDuration"] == 90
    assert (await api.send("GET", path)).json()["retentionDuration"] == 90
    assert (await api.send("PUT", path, {"retentionDuration": 45})).status_code == 400


async def test_a_log_cannot_move_to_a_group_that_already_has_its_name(monitor_api: Api) -> None:
    api = monitor_api
    app = await make_group(api, "app")
    other = await make_group(api, "other")
    log = await make_log(api, app["id"], "web")
    await make_log(api, other["id"], "web")
    clash = await api.send(
        "POST",
        f"{LOGS}/logGroups/{app['id']}/logs/{log['id']}/actions/changeLogGroup",
        {"logGroupId": other["id"]},
    )
    assert clash.status_code == 409
    assert clash.json()["code"] == "IncorrectState"
