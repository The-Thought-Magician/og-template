"""The background work of the compute part, started and stopped with the server. Nothing starts
while containers are off, and with them on the runners are handed to their parts and the loops
start only when functions are on. No Docker socket is touched here."""

import asyncio

import pytest
from fastapi import FastAPI

from app.cloud.compute import running
from app.config import Settings


async def test_nothing_starts_while_containers_are_off(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CLOUD_RUN_CONTAINERS", raising=False)
    monkeypatch.setenv("FUNCTIONS_ENABLED", "true")
    started = await running.start(cloud.state.sessions, cloud_settings)
    assert started.wired == [] and started.tasks == []
    await running.stop(started)
    assert started.stop.is_set()


async def test_containers_on_hand_each_runner_to_its_part_and_stop_hands_none_back(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    monkeypatch.delenv("FUNCTIONS_ENABLED", raising=False)
    started = await running.start(cloud.state.sessions, cloud_settings)
    assert len(started.wired) == 7
    assert started.tasks == []
    await running.stop(started)
    assert started.stop.is_set()


async def test_functions_on_start_the_worker_and_the_poller_until_stop(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    monkeypatch.setenv("FUNCTIONS_ENABLED", "true")
    monkeypatch.setenv("FUNCTIONS_EVENT_SOURCES_ENABLED", "true")
    monkeypatch.setenv("FUNCTIONS_EVENT_POLL_SECONDS", "0.1")
    started = await running.start(cloud.state.sessions, cloud_settings)
    assert len(started.tasks) == 2
    assert not any(task.done() for task in started.tasks)
    await asyncio.wait_for(running.stop(started), timeout=30)
    assert all(task.done() for task in started.tasks)


async def test_functions_on_without_event_sources_start_only_the_worker(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", "true")
    monkeypatch.setenv("FUNCTIONS_ENABLED", "true")
    monkeypatch.setenv("FUNCTIONS_EVENT_SOURCES_ENABLED", "false")
    started = await running.start(cloud.state.sessions, cloud_settings)
    assert len(started.tasks) == 1
    await asyncio.wait_for(running.stop(started), timeout=30)
    assert all(task.done() for task in started.tasks)
