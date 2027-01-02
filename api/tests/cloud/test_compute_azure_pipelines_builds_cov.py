"""The build calls of Azure Pipelines through the server's door: queue, read, list, cancel, delete,
the logs and the timeline, with the keys that may and may not use each definition. No container
starts: the queued build is handed to a recorder."""

from collections.abc import AsyncIterator
from typing import Any, cast

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.compute import azure_pipelines_run as run_mod
from app.cloud.compute.tables_azure_pipelines import AzurePipelineBuild
from app.config import Settings
from tests.cloud.azure_pipelines_support import (
    BUILD_API,
    Door,
    Recorder,
    seed_build,
    seed_definition,
    seed_log,
)


@pytest.fixture
async def door(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Door]:
    monkeypatch.setenv("AZURE_PIPELINES_ENABLED", "true")
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    recorder = Recorder()
    run_mod.use_runner(cast(run_mod.AzureRunner, recorder))
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(cloud), base_url="http://test"
        ) as http:
            yield Door(cloud, cloud_settings, http, recorder)
    finally:
        run_mod.use_runner(None)


def refused(response: httpx.Response) -> tuple[int, str, str]:
    body = response.json()
    return response.status_code, body["typeKey"], body["message"]


async def read_build(cloud: FastAPI, build_id: int) -> AzurePipelineBuild:
    async with cloud.state.sessions.begin() as session:
        row = await session.get(AzurePipelineBuild, build_id)
        assert row is not None
        session.expunge(row)
        return row


async def test_queue_keeps_the_build_with_a_copy_of_its_definition_and_hands_it_over(
    door: Door,
) -> None:
    key = await door.key("")
    definition = await seed_definition(
        door.cloud,
        "ci",
        body={
            "name": "ci",
            "process": {"phases": [{"steps": []}]},
            "variables": {"branch": {"value": "main", "isSecret": False}},
            "jobTimeoutInMinutes": 7,
        },
    )
    response = await door.send(
        "POST",
        f"{BUILD_API}/builds",
        key,
        body={
            "definition": {"id": definition},
            "reason": "ci",
            "sourceBranch": "refs/heads/main",
        },
    )
    assert response.status_code == 200
    out = response.json()
    assert out["buildNumber"] == "1" and out["status"] == "notStarted"
    assert out["reason"] == "ci" and out["sourceBranch"] == "refs/heads/main"
    assert out["definition"] == {"id": definition, "name": "ci", "type": "build"}
    assert door.recorder.started == [out["id"]]
    row = await read_build(door.cloud, out["id"])
    assert row.body["jobTimeoutInMinutes"] == 7
    assert row.body["variables"] == {"branch": {"value": "main", "isSecret": False}}
    assert row.body["definition"] == {"name": "ci", "revision": 1}


async def test_queue_fills_in_the_reason_and_cuts_a_long_branch_name(door: Door) -> None:
    key = await door.key("")
    definition = await seed_definition(door.cloud, "ci")
    response = await door.send(
        "POST",
        f"{BUILD_API}/builds",
        key,
        body={"definition": {"id": definition}, "sourceBranch": "b" * 300},
    )
    out = response.json()
    assert out["reason"] == "manual"
    assert out["sourceBranch"] == "b" * 256
    assert out["buildNumber"] == "1"


async def test_the_second_build_of_a_definition_is_numbered_after_the_first(door: Door) -> None:
    key = await door.key("")
    definition = await seed_definition(door.cloud, "ci")
    first = await door.send(
        "POST", f"{BUILD_API}/builds", key, body={"definition": {"id": definition}}
    )
    second = await door.send(
        "POST", f"{BUILD_API}/builds", key, body={"definition": {"id": definition}}
    )
    assert (first.json()["buildNumber"], second.json()["buildNumber"]) == ("1", "2")


async def test_queue_needs_the_definition_named_by_a_whole_number_id(door: Door) -> None:
    key = await door.key("")
    for body in ({}, {"definition": {"name": "ci"}}, {"definition": {"id": "4"}}):
        response = await door.send("POST", f"{BUILD_API}/builds", key, body=body)
        assert refused(response) == (
            400,
            "ValidationException",
            "The build names its definition by its ID.",
        )
    assert door.recorder.started == []


async def test_queue_refuses_a_field_this_machine_does_not_read(door: Door) -> None:
    key = await door.key("")
    definition = await seed_definition(door.cloud, "ci")
    response = await door.send(
        "POST",
        f"{BUILD_API}/builds",
        key,
        body={"definition": {"id": definition}, "parameters": "x"},
    )
    assert refused(response) == (
        400,
        "NotSupportedException",
        "The build field parameters is not read on this machine.",
    )


async def test_queue_refuses_a_body_that_is_not_an_object(door: Door) -> None:
    key = await door.key("")
    response = await door.send("POST", f"{BUILD_API}/builds", key, raw=b"[]")
    assert refused(response) == (400, "ValidationException", "The build is a JSON object.")


async def test_queue_of_a_definition_the_key_may_not_use_is_not_found(door: Door) -> None:
    key = await door.key("app-")
    other = await seed_definition(door.cloud, "other")
    response = await door.send(
        "POST", f"{BUILD_API}/builds", key, body={"definition": {"id": other}}
    )
    assert refused(response) == (404, "NotFoundException", "The definition was not found.")
    assert door.recorder.started == []


async def test_queue_of_a_definition_of_another_project_is_not_found(door: Door) -> None:
    key = await door.key("")
    elsewhere = await seed_definition(door.cloud, "ci", project="proj2")
    response = await door.send(
        "POST", f"{BUILD_API}/builds", key, body={"definition": {"id": elsewhere}}
    )
    assert refused(response)[0] == 404


async def test_queue_stops_at_the_limit_of_builds_running_on_this_machine(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_PIPELINES_MAX_RUNNING", "1")
    definition = await seed_definition(door.cloud, "ci")
    await seed_build(door.cloud, definition, status="inProgress", result=None, organization="org9")
    response = await door.send(
        "POST", f"{BUILD_API}/builds", await door.key(""), body={"definition": {"id": definition}}
    )
    assert refused(response) == (
        429,
        "TooManyRequestsException",
        "Too many builds are running on this machine: try again when one has ended.",
    )
    assert door.recorder.started == []


async def test_a_build_being_cancelled_counts_toward_the_limit(
    door: Door, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AZURE_PIPELINES_MAX_RUNNING", "1")
    definition = await seed_definition(door.cloud, "ci")
    await seed_build(door.cloud, definition, status="cancelling", result=None)
    response = await door.send(
        "POST", f"{BUILD_API}/builds", await door.key(""), body={"definition": {"id": definition}}
    )
    assert refused(response)[0] == 429


async def test_a_definition_with_no_job_timeout_takes_the_machine_limit(door: Door) -> None:
    definition = await seed_definition(
        door.cloud, "ci", body={"name": "ci", "process": {"phases": []}}
    )
    response = await door.send(
        "POST",
        f"{BUILD_API}/builds",
        await door.key(""),
        body={"definition": {"id": definition}},
    )
    row = await read_build(door.cloud, response.json()["id"])
    assert row.body["jobTimeoutInMinutes"] == 60  # the machine's default limit


async def test_a_key_with_no_prefix_sees_no_build_and_no_list(door: Door) -> None:
    key = await door.key(None)
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    listed = await door.send("GET", f"{BUILD_API}/builds", key)
    assert listed.json() == {"count": 0, "value": []}
    assert refused(await door.send("GET", f"{BUILD_API}/builds/{build}", key))[0] == 404


async def test_a_build_shows_its_times_and_result_only_when_they_are_set(door: Door) -> None:
    key = await door.key("")
    definition = await seed_definition(door.cloud, "ci")
    done = await seed_build(door.cloud, definition, result="succeeded")
    queued = await seed_build(
        door.cloud, definition, status="notStarted", result=None, started=False, finished=False
    )
    out = (await door.send("GET", f"{BUILD_API}/builds/{done}", key)).json()
    assert out["startTime"] == "2027-01-01T12:00:00.000Z"
    assert out["finishTime"] == "2027-01-01T12:00:00.000Z"
    assert out["result"] == "succeeded"
    assert out["url"].endswith(f"/_apis/build/builds/{done}")
    waiting = (await door.send("GET", f"{BUILD_API}/builds/{queued}", key)).json()
    assert "startTime" not in waiting and "finishTime" not in waiting
    assert "result" not in waiting and waiting["queueTime"] == "2027-01-01T12:00:00.000Z"


async def test_a_build_of_another_project_or_no_build_is_not_found(door: Door) -> None:
    key = await door.key("")
    definition = await seed_definition(door.cloud, "ci")
    elsewhere = await seed_build(door.cloud, definition, project="proj2")
    for build in (elsewhere, 999_999):
        response = await door.send("GET", f"{BUILD_API}/builds/{build}", key)
        assert refused(response) == (404, "NotFoundException", "The build was not found.")


async def test_a_build_of_a_name_the_key_may_not_use_is_not_found(door: Door) -> None:
    other = await seed_build(door.cloud, await seed_definition(door.cloud, "other"))
    response = await door.send("GET", f"{BUILD_API}/builds/{other}", await door.key("app-"))
    assert refused(response)[0] == 404
    own = await seed_build(door.cloud, await seed_definition(door.cloud, "app-ci"))
    response = await door.send("GET", f"{BUILD_API}/builds/{own}", await door.key("app-"))
    assert response.status_code == 200


async def test_a_build_id_that_is_not_a_whole_number_is_refused(door: Door) -> None:
    response = await door.send("GET", f"{BUILD_API}/builds/abc", await door.key(""))
    assert refused(response) == (400, "ValidationException", "The build is a whole number.")


async def test_the_list_shows_the_newest_builds_first_and_counts_them(door: Door) -> None:
    definition = await seed_definition(door.cloud, "ci")
    ids = [await seed_build(door.cloud, definition, number=str(n)) for n in (1, 2, 3)]
    out = (await door.send("GET", f"{BUILD_API}/builds", await door.key(""))).json()
    assert out["count"] == 3
    assert [item["id"] for item in out["value"]] == sorted(ids, reverse=True)


async def test_the_list_page_size_comes_from_top_and_is_never_below_one(door: Door) -> None:
    key = await door.key("")
    definition = await seed_definition(door.cloud, "ci")
    ids = [await seed_build(door.cloud, definition, number=str(n)) for n in (1, 2)]
    page = (await door.send("GET", f"{BUILD_API}/builds?$top=1", key)).json()
    assert [item["id"] for item in page["value"]] == [ids[1]]
    smallest = (await door.send("GET", f"{BUILD_API}/builds?top=0", key)).json()
    assert smallest["count"] == 1
    bad = await door.send("GET", f"{BUILD_API}/builds?$top=many", key)
    assert refused(bad) == (
        400,
        "ValidationException",
        "The builds filter holds a whole number that is not one.",
    )


async def test_the_list_filters_by_definition_status_and_result(door: Door) -> None:
    key = await door.key("")
    first = await seed_definition(door.cloud, "first")
    second = await seed_definition(door.cloud, "second")
    a_done = await seed_build(door.cloud, first, result="succeeded")
    a_open = await seed_build(door.cloud, first, status="inProgress", result=None)
    b_failed = await seed_build(door.cloud, second, result="failed")

    async def listed(query: str) -> list[int]:
        out = (await door.send("GET", f"{BUILD_API}/builds?{query}", key)).json()
        return sorted(item["id"] for item in out["value"])

    assert await listed(f"definitions={first}") == sorted([a_done, a_open])
    assert await listed("statusFilter=completed") == sorted([a_done, b_failed])
    assert await listed("resultFilter=none") == [a_open]
    assert await listed("resultFilter=failed,none") == sorted([a_open, b_failed])


async def test_the_list_refuses_a_filter_or_order_this_machine_does_not_read(door: Door) -> None:
    key = await door.key("")
    unknown = await door.send("GET", f"{BUILD_API}/builds?branchName=main", key)
    assert refused(unknown) == (
        400,
        "NotSupportedException",
        "The build filter branchName is not read on this machine.",
    )
    oldest = await door.send("GET", f"{BUILD_API}/builds?queryOrder=queueTimeAscending", key)
    assert refused(oldest) == (
        400,
        "NotSupportedException",
        "Only the newest builds first is read on this machine.",
    )


async def test_the_list_refuses_a_malformed_definition_status_or_result_filter(door: Door) -> None:
    key = await door.key("")
    cases = {
        "definitions=1,x": "The builds filter holds a whole number that is not one.",
        "statusFilter=done": "statusFilter is a list of notStarted, inProgress, cancelling and "
        "completed.",
        "resultFilter=won": "resultFilter is a list of succeeded, partiallySucceeded, failed, "
        "canceled and none.",
    }
    for query, message in cases.items():
        response = await door.send("GET", f"{BUILD_API}/builds?{query}", key)
        assert refused(response)[2] == message


async def test_the_list_of_a_key_holds_only_the_builds_of_names_it_may_use(door: Door) -> None:
    mine = await seed_build(door.cloud, await seed_definition(door.cloud, "app-ci"))
    theirs = await seed_build(door.cloud, await seed_definition(door.cloud, "other"))
    limited = (await door.send("GET", f"{BUILD_API}/builds", await door.key("app-"))).json()
    assert [item["id"] for item in limited["value"]] == [mine]
    everything = (await door.send("GET", f"{BUILD_API}/builds", await door.key(""))).json()
    assert sorted(item["id"] for item in everything["value"]) == sorted([mine, theirs])


async def test_cancel_marks_a_running_build_as_cancelling(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(
        door.cloud, await seed_definition(door.cloud, "ci"), status="inProgress", result=None
    )
    response = await door.send(
        "PATCH", f"{BUILD_API}/builds/{build}", key, body={"status": "cancelling"}
    )
    assert response.json()["status"] == "cancelling"
    assert (await read_build(door.cloud, build)).cancel_requested is True


async def test_cancel_of_a_finished_build_changes_nothing(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    response = await door.send(
        "PATCH", f"{BUILD_API}/builds/{build}", key, body={"status": "cancelling"}
    )
    assert response.json()["status"] == "completed"
    assert (await read_build(door.cloud, build)).cancel_requested is False


async def test_a_patch_with_no_status_changes_nothing(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(
        door.cloud, await seed_definition(door.cloud, "ci"), status="inProgress", result=None
    )
    response = await door.send("PATCH", f"{BUILD_API}/builds/{build}", key, body={})
    assert response.json()["status"] == "inProgress"
    assert (await read_build(door.cloud, build)).cancel_requested is False


async def test_a_patch_may_only_cancel_and_reads_only_the_status(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(
        door.cloud, await seed_definition(door.cloud, "ci"), status="inProgress", result=None
    )
    finish = await door.send(
        "PATCH", f"{BUILD_API}/builds/{build}", key, body={"status": "completed"}
    )
    assert refused(finish) == (
        400,
        "NotSupportedException",
        "A build can only be cancelled: its status is set by the machine.",
    )
    other_field = await door.send(
        "PATCH", f"{BUILD_API}/builds/{build}", key, body={"reason": "ci"}
    )
    assert refused(other_field) == (
        400,
        "NotSupportedException",
        "The build field reason is not read on this machine.",
    )


async def test_a_patch_with_no_object_body_is_refused(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    for raw in (b"[]", b""):
        response = await door.send("PATCH", f"{BUILD_API}/builds/{build}", key, raw=raw)
        assert refused(response) == (400, "ValidationException", "The build is a JSON object.")


async def test_delete_removes_a_finished_build_and_refuses_a_running_one(door: Door) -> None:
    key = await door.key("")
    definition = await seed_definition(door.cloud, "ci")
    done = await seed_build(door.cloud, definition)
    running = await seed_build(door.cloud, definition, status="inProgress", result=None)
    gone = await door.send("DELETE", f"{BUILD_API}/builds/{done}", key)
    assert gone.status_code == 204
    assert refused(await door.send("GET", f"{BUILD_API}/builds/{done}", key))[0] == 404
    kept = await door.send("DELETE", f"{BUILD_API}/builds/{running}", key)
    assert refused(kept) == (
        400,
        "ValidationException",
        "A build that is still running cannot be deleted: cancel it and wait for it to end.",
    )


async def test_the_logs_list_each_step_with_its_line_count(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    await seed_log(door.cloud, build, 2, "second\n")
    await seed_log(door.cloud, build, 1, "one\ntwo\n")
    out = (await door.send("GET", f"{BUILD_API}/builds/{build}/logs", key)).json()
    assert out["count"] == 2
    assert [item["id"] for item in out["value"]] == [1, 2]
    assert out["value"][0]["lineCount"] == 2
    assert out["value"][0]["url"].endswith(f"/builds/{build}/logs/1")


async def test_a_log_is_plain_text_of_the_whole_step_or_the_lines_asked_for(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    await seed_log(door.cloud, build, 1, "a\nb\nc")
    url = f"{BUILD_API}/builds/{build}/logs/1"
    whole = await door.send("GET", url, key)
    assert whole.text == "a\nb\nc\n"
    assert whole.headers["content-type"].startswith("text/plain")
    assert (await door.send("GET", f"{url}?startLine=2&endLine=3", key)).text == "b\nc\n"
    assert (await door.send("GET", f"{url}?startLine=0&endLine=1", key)).text == "a\n"
    assert (await door.send("GET", f"{url}?endLine=99", key)).text == "a\nb\nc\n"


async def test_an_empty_log_reads_as_nothing(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    await seed_log(door.cloud, build, 1, "")
    response = await door.send("GET", f"{BUILD_API}/builds/{build}/logs/1", key)
    assert response.text == ""


async def test_a_log_line_or_log_id_that_is_not_a_number_is_refused(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    await seed_log(door.cloud, build, 1, "a\n")
    by_line = await door.send("GET", f"{BUILD_API}/builds/{build}/logs/1?startLine=x", key)
    assert refused(by_line)[2] == "A line number is a whole number."
    by_id = await door.send("GET", f"{BUILD_API}/builds/{build}/logs/one", key)
    assert refused(by_id)[2] == "The log is a whole number."


async def test_a_log_the_build_does_not_have_is_not_found(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    response = await door.send("GET", f"{BUILD_API}/builds/{build}/logs/9", key)
    assert refused(response) == (404, "NotFoundException", "The log was not found.")


async def test_the_timeline_holds_its_records_and_a_change_number(door: Door) -> None:
    key = await door.key("")
    record: dict[str, Any] = {"id": "r1", "type": "Task"}
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"), timeline=[record])
    out = (await door.send("GET", f"{BUILD_API}/builds/{build}/timeline", key)).json()
    assert out["id"] == f"timeline-{build}"
    assert out["changeId"] == 2
    assert out["records"] == [record]
    assert out["lastChangedOn"] == "2027-01-01T12:00:00.000Z"
    again = await door.send("GET", f"{BUILD_API}/builds/{build}/timeline/timeline-{build}", key)
    assert again.status_code == 200
    other = await door.send("GET", f"{BUILD_API}/builds/{build}/timeline/other", key)
    assert refused(other) == (404, "NotFoundException", "The timeline was not found.")


async def test_a_timeline_of_a_build_not_yet_started_is_dated_by_its_queue_time(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(
        door.cloud,
        await seed_definition(door.cloud, "ci"),
        status="notStarted",
        result=None,
        started=False,
        finished=False,
    )
    out = (await door.send("GET", f"{BUILD_API}/builds/{build}/timeline", key)).json()
    assert out["lastChangedOn"] == "2027-01-01T12:00:00.000Z"


async def test_a_route_this_machine_does_not_serve_is_refused(door: Door) -> None:
    key = await door.key("")
    build = await seed_build(door.cloud, await seed_definition(door.cloud, "ci"))
    routes = [
        ("GET", f"{BUILD_API}/builds/{build}/other"),
        ("POST", f"{BUILD_API}/builds/{build}"),
        ("PUT", f"{BUILD_API}/builds"),
        ("DELETE", f"{BUILD_API}/builds"),
        ("POST", f"{BUILD_API}/builds/{build}/logs"),
        ("GET", f"{BUILD_API}/builds/{build}/logs/1/extra"),
        ("GET", f"{BUILD_API}/builds/{build}/timeline/a/b"),
    ]
    for method, path in routes:
        response = await door.send(method, path, key, raw=b"{}" if method == "POST" else None)
        assert refused(response) == (
            400,
            "NotSupportedException",
            "This Azure DevOps call is not served on this machine.",
        ), (method, path)
