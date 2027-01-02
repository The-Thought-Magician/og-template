"""Listen and Write, the two gRPC streams, driven through their generators on the cloud's sessions.
The writes and reads that move them go through the HTTP door, so the two see the same rows."""

import asyncio
from collections.abc import AsyncIterator, Callable
from typing import Any

import pytest
from fastapi import FastAPI

from app.cloud.call import Refused
from app.cloud.data import google_listen, google_write
from app.cloud.data.google_names import Scope
from app.config import Settings

from .data_google_support import DB, DOCS, Google, google, google_on, limited_google  # noqa: F401

USERS = f"{DOCS}/users"
ALL = Scope("test-key", None, None)


def num(value: int) -> dict:
    return {"integerValue": str(value)}


async def until(moved: asyncio.Event, done: Callable[[], bool]) -> None:
    """Waits until the predicate holds, each time the listener has sent something new."""
    while not done():
        moved.clear()
        await asyncio.wait_for(moved.wait(), 10)


def changes(seen: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [message[kind] for message in seen if kind in message]


def target_changes(seen: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [
        message["targetChange"]
        for message in seen
        if "targetChange" in message and message["targetChange"]["targetChangeType"] == kind
    ]


async def test_listen_on_documents_sends_the_snapshot_then_each_change(
    google: Google, cloud: FastAPI, cloud_settings: Settings
) -> None:
    await google.ok("POST", f"/v1/{USERS}", {"fields": {"n": num(1)}}, "documentId=l1")
    seen: list[dict[str, Any]] = []
    moved = asyncio.Event()
    gate = asyncio.Event()

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {
            "addTarget": {"targetId": 7, "documents": {"documents": [f"{USERS}/l1", f"{USERS}/l2"]}}
        }
        await gate.wait()
        yield {"removeTarget": 7}

    async def consume() -> None:
        async for answer in google_listen.listen(
            cloud.state.sessions, cloud_settings, ALL, requests()
        ):
            seen.append(answer)
            moved.set()

    task = asyncio.create_task(consume())
    await until(moved, lambda: bool(target_changes(seen, "CURRENT")))
    assert [d["document"]["name"] for d in changes(seen, "documentChange")] == [f"{USERS}/l1"]
    assert target_changes(seen, "ADD")[0]["targetIds"] == [7]

    await google.ok("PATCH", f"/v1/{USERS}/l1", {"fields": {"n": num(2)}})
    await google.ok("POST", f"/v1/{USERS}", {"fields": {}}, "documentId=l2")
    await until(moved, lambda: len(changes(seen, "documentChange")) >= 3)
    await google.ok("DELETE", f"/v1/{USERS}/l1")
    await until(moved, lambda: bool(changes(seen, "documentDelete")))
    assert changes(seen, "documentDelete")[0]["document"] == f"{USERS}/l1"
    gate.set()
    await asyncio.wait_for(task, 10)
    assert target_changes(seen, "REMOVE")[-1]["targetIds"] == [7]


async def test_listen_on_a_query_sends_a_removal_when_a_document_leaves(
    google: Google, cloud: FastAPI, cloud_settings: Settings
) -> None:
    await google.ok("POST", f"/v1/{USERS}", {"fields": {"n": num(0)}}, "documentId=q0")
    await google.ok("POST", f"/v1/{USERS}", {"fields": {"n": num(5)}}, "documentId=q5")
    query = {
        "parent": DOCS,
        "structuredQuery": {
            "from": [{"collectionId": "users"}],
            "where": {
                "fieldFilter": {"field": {"fieldPath": "n"}, "op": "GREATER_THAN", "value": num(0)}
            },
        },
    }
    seen: list[dict[str, Any]] = []
    moved = asyncio.Event()
    gate = asyncio.Event()

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"addTarget": {"targetId": 3, "query": query}}
        await gate.wait()
        yield {"removeTarget": 3}

    async def consume() -> None:
        async for answer in google_listen.listen(
            cloud.state.sessions, cloud_settings, ALL, requests()
        ):
            seen.append(answer)
            moved.set()

    task = asyncio.create_task(consume())
    await until(moved, lambda: bool(target_changes(seen, "CURRENT")))
    first = [d["document"]["name"] for d in changes(seen, "documentChange")]
    assert first == [f"{USERS}/q5"]
    await google.ok("PATCH", f"/v1/{USERS}/q0", {"fields": {"n": num(3)}})
    await until(moved, lambda: len(changes(seen, "documentChange")) >= 2)
    await google.ok("PATCH", f"/v1/{USERS}/q5", {"fields": {"n": num(0)}})
    await until(moved, lambda: bool(changes(seen, "documentRemove")))
    assert changes(seen, "documentRemove")[0]["document"] == f"{USERS}/q5"
    gate.set()
    await asyncio.wait_for(task, 10)


async def test_listen_with_a_resume_token_resets_and_sends_a_snapshot(
    google: Google, cloud: FastAPI, cloud_settings: Settings
) -> None:
    await google.ok("POST", f"/v1/{USERS}", {"fields": {}}, "documentId=r1")
    seen: list[dict[str, Any]] = []
    moved = asyncio.Event()
    gate = asyncio.Event()

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {
            "addTarget": {
                "targetId": 4,
                "resumeToken": "AAAA",
                "documents": {"documents": [f"{USERS}/r1"]},
            }
        }
        await gate.wait()

    async def consume() -> None:
        async for answer in google_listen.listen(
            cloud.state.sessions, cloud_settings, ALL, requests()
        ):
            seen.append(answer)
            moved.set()

    task = asyncio.create_task(consume())
    await until(moved, lambda: bool(target_changes(seen, "CURRENT")))
    kinds = [m["targetChange"]["targetChangeType"] for m in seen if "targetChange" in m]
    assert kinds[:3] == ["ADD", "RESET", "CURRENT"]
    gate.set()
    await asyncio.wait_for(task, 10)


async def test_listen_closes_the_snapshot_and_each_change_batch_with_no_change(
    google: Google, cloud: FastAPI, cloud_settings: Settings
) -> None:
    # The official clients push a snapshot only when a NO_CHANGE with no target ids comes after the
    # changes, so the first snapshot and each later change are each closed by one.
    await google.ok("POST", f"/v1/{USERS}", {"fields": {"n": num(1)}}, "documentId=nc1")
    seen: list[dict[str, Any]] = []
    moved = asyncio.Event()
    gate = asyncio.Event()

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"addTarget": {"targetId": 9, "documents": {"documents": [f"{USERS}/nc1"]}}}
        await gate.wait()

    async def consume() -> None:
        async for answer in google_listen.listen(
            cloud.state.sessions, cloud_settings, ALL, requests()
        ):
            seen.append(answer)
            moved.set()

    task = asyncio.create_task(consume())
    await until(moved, lambda: len(target_changes(seen, "NO_CHANGE")) >= 1)
    kinds = [m["targetChange"]["targetChangeType"] for m in seen if "targetChange" in m]
    assert kinds == ["ADD", "CURRENT", "NO_CHANGE"]
    closed = target_changes(seen, "NO_CHANGE")[0]
    assert closed["targetIds"] == [] and closed["readTime"]
    # Polls that find no change send nothing, so no snapshot is closed without a change.
    await asyncio.sleep(1.5)
    assert len(target_changes(seen, "NO_CHANGE")) == 1

    await google.ok("PATCH", f"/v1/{USERS}/nc1", {"fields": {"n": num(2)}})
    await until(moved, lambda: len(target_changes(seen, "NO_CHANGE")) >= 2)
    second = target_changes(seen, "NO_CHANGE")[1]
    position = next(i for i, m in enumerate(seen) if m.get("targetChange") is second)
    assert "documentChange" in seen[position - 1]
    gate.set()
    await asyncio.wait_for(task, 10)


async def test_listen_once_removes_the_target_after_its_snapshot(
    google: Google, cloud: FastAPI, cloud_settings: Settings
) -> None:
    seen: list[dict[str, Any]] = []
    moved = asyncio.Event()
    gate = asyncio.Event()

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {
            "addTarget": {
                "targetId": 5,
                "once": True,
                "documents": {"documents": [f"{USERS}/none"]},
            }
        }
        await gate.wait()

    async def consume() -> None:
        async for answer in google_listen.listen(
            cloud.state.sessions, cloud_settings, ALL, requests()
        ):
            seen.append(answer)
            moved.set()

    task = asyncio.create_task(consume())
    await until(moved, lambda: bool(target_changes(seen, "REMOVE")))
    kinds = [m["targetChange"]["targetChangeType"] for m in seen if "targetChange" in m]
    assert kinds == ["ADD", "CURRENT", "NO_CHANGE", "REMOVE"]
    gate.set()
    await asyncio.wait_for(task, 10)


async def test_listen_refuses_a_repeated_target_and_a_stray_removal(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"addTarget": {"targetId": 1, "documents": {"documents": [f"{USERS}/a"]}}}
        yield {"addTarget": {"targetId": 1, "documents": {"documents": [f"{USERS}/a"]}}}

    with pytest.raises(Refused) as repeated:
        async for _ in google_listen.listen(cloud.state.sessions, cloud_settings, ALL, requests()):
            pass
    assert repeated.value.code == "ALREADY_EXISTS"

    async def stray() -> AsyncIterator[dict[str, Any]]:
        yield {"removeTarget": 99}

    with pytest.raises(Refused) as missing:
        async for _ in google_listen.listen(cloud.state.sessions, cloud_settings, ALL, stray()):
            pass
    assert missing.value.code == "NOT_FOUND"


async def test_listen_refuses_bad_targets(cloud: FastAPI, cloud_settings: Settings) -> None:
    cases = [
        {"addTarget": {"targetId": 0, "documents": {"documents": [f"{USERS}/a"]}}},
        {"addTarget": {"targetId": 2, "documents": {"documents": []}}},
        {"addTarget": {"targetId": 3, "documents": {"documents": [f"{USERS}/a", "x/y"]}}},
        {"addTarget": {"targetId": 6}},
        {"labels": {}},
    ]
    for message in cases:

        async def requests(item: dict[str, Any] = message) -> AsyncIterator[dict[str, Any]]:
            yield item

        with pytest.raises(Refused):
            async for _ in google_listen.listen(
                cloud.state.sessions, cloud_settings, ALL, requests()
            ):
                pass


async def test_listen_is_refused_for_another_key_prefix(
    cloud: FastAPI, cloud_settings: Settings
) -> None:
    scope = Scope("test-limited", "app-", None)

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {
            "addTarget": {
                "targetId": 1,
                "documents": {"documents": ["projects/p/databases/(default)/documents/users/a"]},
            }
        }

    with pytest.raises(Refused) as denied:
        async for _ in google_listen.listen(
            cloud.state.sessions, cloud_settings, scope, requests()
        ):
            pass
    assert denied.value.code == "PERMISSION_DENIED"


async def test_listen_is_off_by_default(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GOOGLE_DATA_ENABLED", "false")

    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"removeTarget": 1}

    with pytest.raises(Refused) as off:
        async for _ in google_listen.listen(cloud.state.sessions, cloud_settings, ALL, requests()):
            pass
    assert off.value.code == "UNAVAILABLE"


async def test_write_stream_answers_each_request_that_has_writes(
    google: Google, cloud: FastAPI
) -> None:
    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"database": DB}
        yield {"writes": [{"update": {"name": f"{USERS}/w1", "fields": {"n": num(1)}}}]}
        yield {"writes": []}
        yield {
            "writes": [
                {"update": {"name": f"{USERS}/w2", "fields": {}}},
                {"delete": f"{USERS}/w1"},
            ]
        }

    answers = [answer async for answer in google_write.write(cloud.state.sessions, ALL, requests())]
    assert len(answers) == 3
    assert answers[0]["streamId"] and answers[0]["streamToken"]
    assert answers[1]["streamId"] == answers[0]["streamId"]
    assert len(answers[1]["writeResults"]) == 1
    assert len(answers[2]["writeResults"]) == 2
    assert await google.refused("GET", f"/v1/{USERS}/w1") == "NOT_FOUND"
    assert (await google.ok("GET", f"/v1/{USERS}/w2"))["name"].endswith("w2")


async def test_two_write_streams_at_once_take_turns(cloud: FastAPI) -> None:
    await _seed_counter(cloud)

    def writer() -> AsyncIterator[dict[str, Any]]:
        async def requests() -> AsyncIterator[dict[str, Any]]:
            yield {"database": DB}
            for _ in range(3):
                yield {
                    "writes": [
                        {
                            "transform": {
                                "document": f"{USERS}/cnt",
                                "fieldTransforms": [{"fieldPath": "n", "increment": num(1)}],
                            }
                        }
                    ]
                }

        return google_write.write(cloud.state.sessions, ALL, requests())

    async def run(stream: AsyncIterator[dict[str, Any]]) -> int:
        return len([answer async for answer in stream])

    counts = await asyncio.gather(run(writer()), run(writer()))
    assert counts == [4, 4]
    from app.cloud.data import google_documents as docs  # the rows, read directly

    async with cloud.state.sessions.begin() as session:
        row = await docs.row_of(session, DB, f"{USERS}/cnt")
        assert row is not None and row.fields["n"] == {"integerValue": "6"}


async def _seed_counter(cloud: FastAPI) -> None:
    async def requests() -> AsyncIterator[dict[str, Any]]:
        yield {"database": DB}
        yield {"writes": [{"update": {"name": f"{USERS}/cnt", "fields": {"n": num(0)}}}]}

    async for _ in google_write.write(cloud.state.sessions, ALL, requests()):
        pass


async def test_write_stream_refuses_bad_and_foreign_databases(
    cloud: FastAPI, limited_google: Google
) -> None:
    async def no_database() -> AsyncIterator[dict[str, Any]]:
        yield {"database": "not-a-database"}

    with pytest.raises(Refused) as bad:
        async for _ in google_write.write(cloud.state.sessions, ALL, no_database()):
            pass
    assert bad.value.code == "INVALID_ARGUMENT"

    async def foreign() -> AsyncIterator[dict[str, Any]]:
        yield {"database": DB}

    with pytest.raises(Refused) as denied:
        async for _ in google_write.write(
            cloud.state.sessions, Scope("k", "app-", None), foreign()
        ):
            pass
    assert denied.value.code == "PERMISSION_DENIED"
