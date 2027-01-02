"""The Azure SQL container rules, through the server's door: the port range and the instance and
memory limits, a server that stops, and a server whose container never answers. The fake driver is
the one of the server tests; a start that never answers is made by `fail_every_command`, and a
command that fails by `fail_command`.
"""

from collections.abc import Callable, Coroutine
from typing import Any

import pytest

from app.cloud.sql import azure_engine as engine

from .test_sql_azure_servers import (  # noqa: F401  (the fixtures and helpers of the server tests)
    PG,
    PG_VERSION,
    Result,
    Setup,
    auth_header,
    azure,
    create_server,
    driver,
    server_body,
)


def fail_every_command(monkeypatch: pytest.MonkeyPatch, fake: Any) -> None:
    """Every command in every container fails, so no server ever answers its ready check. The
    ready check gets two tries and no wait."""
    monkeypatch.setattr(engine, "READY_TRIES", 2)
    monkeypatch.setattr(engine, "READY_WAIT", 0.0)

    async def execute(
        container_id: str,
        argv: list[str],
        timeout_s: int = 60,
        *,
        env: dict[str, str] | None = None,
    ) -> Result:
        fake.execs.append(list(argv))
        fake.envs.append(dict(env or {}))
        return Result(1, "")

    monkeypatch.setattr(fake, "execute", execute)


def fail_command(monkeypatch: pytest.MonkeyPatch, fake: Any, word: str) -> None:
    """The command that has `word` in its words fails; every other command runs as before."""
    original: Callable[..., Coroutine[Any, Any, Result]] = fake.execute

    async def execute(
        container_id: str,
        argv: list[str],
        timeout_s: int = 60,
        *,
        env: dict[str, str] | None = None,
    ) -> Result:
        if word not in argv:
            return await original(container_id, argv, timeout_s, env=env)
        fake.execs.append(list(argv))
        fake.envs.append(dict(env or {}))
        return Result(1, "")

    monkeypatch.setattr(fake, "execute", execute)


async def test_a_server_is_refused_when_its_port_range_has_no_free_port(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SQL_AZURE_PORT_FROM", "26200")
    monkeypatch.setenv("SQL_AZURE_PORT_TO", "26200")
    monkeypatch.setenv("SQL_AZURE_TOTAL_MEMORY_MB", "100000")
    assert (await create_server(azure, "app-db")).status_code == 201
    second = await create_server(azure, "app-two")
    assert second.status_code == 400
    assert second.json()["error"]["code"] == "NotSupported"
    assert "No port is free" in second.json()["error"]["message"]


async def test_a_server_is_refused_past_the_instance_limit(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SQL_AZURE_MAX_INSTANCES", "1")
    assert (await create_server(azure, "app-db")).status_code == 201
    second = await create_server(azure, "app-two")
    assert second.status_code == 400
    assert "no room for another instance" in second.json()["error"]["message"]


async def test_a_server_is_refused_when_the_memory_total_has_no_room_left(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first server takes 4096 MB of 5000; a 2048 MB server would make 6144.
    monkeypatch.setenv("SQL_AZURE_TOTAL_MEMORY_MB", "5000")
    assert (await create_server(azure, "app-db")).status_code == 201
    small = server_body()
    small["sku"] = {"name": "Standard_B1ms", "tier": "Burstable"}
    second = await azure.http.put(
        f"{PG}/app-two?{PG_VERSION}", json=small, headers=auth_header(azure)
    )
    assert second.status_code == 400
    assert "no memory left" in second.json()["error"]["message"]
    assert (
        await azure.http.get(f"{PG}/app-two?{PG_VERSION}", headers=auth_header(azure))
    ).status_code == 404


async def test_a_server_that_never_answers_is_removed_with_its_container_and_volumes(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    fail_every_command(monkeypatch, azure.driver)
    response = await create_server(azure, "app-db")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "NotSupported"
    assert "did not start in time" in response.json()["error"]["message"]
    assert azure.driver.removed, "the container of the failed start is removed"
    assert azure.driver.volumes == set(), "both volumes of the failed start are removed"
    gone = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert gone.status_code == 404


async def test_a_server_that_does_not_answer_after_a_restart_is_kept_failed_with_its_data(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert (await create_server(azure)).status_code == 201
    fail_every_command(monkeypatch, azure.driver)
    restarted = await azure.http.post(
        f"{PG}/app-db/restart?{PG_VERSION}", headers=auth_header(azure)
    )
    # The call still answers; the server says it failed.
    assert restarted.status_code == 200
    got = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert got.json()["properties"]["state"] == "Failed"
    assert azure.driver.removed, "the container that did not answer is removed"
    assert len(azure.driver.volumes) == 2, "the data and backup volumes are kept"


async def test_a_failed_server_is_stopped_without_a_container_and_shows_stopped(
    azure: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await create_server(azure)
    fail_every_command(monkeypatch, azure.driver)
    await azure.http.post(f"{PG}/app-db/restart?{PG_VERSION}", headers=auth_header(azure))
    stopped = await azure.http.post(f"{PG}/app-db/stop?{PG_VERSION}", headers=auth_header(azure))
    assert stopped.status_code == 200
    got = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert got.json()["properties"]["state"] == "Stopped"


async def test_a_stopped_server_starts_with_a_new_container_and_a_running_one_is_left_alone(
    azure: Setup,
) -> None:
    await create_server(azure)
    stopped = await azure.http.post(f"{PG}/app-db/stop?{PG_VERSION}", headers=auth_header(azure))
    assert stopped.status_code == 200
    before = len(azure.driver.runs)
    started = await azure.http.post(f"{PG}/app-db/start?{PG_VERSION}", headers=auth_header(azure))
    assert started.status_code == 200
    assert len(azure.driver.runs) == before + 1
    got = await azure.http.get(f"{PG}/app-db?{PG_VERSION}", headers=auth_header(azure))
    assert got.json()["properties"]["state"] == "Ready"
    again = await azure.http.post(f"{PG}/app-db/start?{PG_VERSION}", headers=auth_header(azure))
    assert again.status_code == 200
    assert len(azure.driver.runs) == before + 1
