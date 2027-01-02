"""The store's failure paths that the lifecycle tests do not reach: a stop, start or update that a
driver error stops, a start of a failed app, the pause between health checks, the name prefix read
from settings, and a catalogue file with one slug twice. No Docker, no database."""

import json
from pathlib import Path
from typing import cast

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.store import catalogue, lifecycle, plan
from app.store.refusal import Refused
from tests.test_store_lifecycle import RECIPE, FakeDriver, FakeSession, app_row, settings


def session() -> AsyncSession:
    return cast(AsyncSession, FakeSession())


SECRET_LEAK = "APP_SECRET=leaked"


async def test_a_driver_error_stopping_an_app_is_saved_as_failed_in_plain_words() -> None:
    row = await lifecycle.stop(session(), FakeDriver(fail_on="stop"), app_row("running"))
    assert row.status == "failed"
    assert row.last_error is not None
    assert SECRET_LEAK not in row.last_error


async def test_a_driver_error_starting_an_app_is_saved_as_failed_in_plain_words() -> None:
    row = await lifecycle.start(
        session(), FakeDriver(fail_on="start"), app_row("stopped"), [], settings()
    )
    assert row.status == "failed"
    assert row.last_error is not None
    assert SECRET_LEAK not in row.last_error


async def test_a_driver_error_updating_an_app_is_saved_as_failed_and_keeps_its_old_images() -> None:
    running = app_row("running")
    row = await lifecycle.update(
        session(), FakeDriver(fail_on="pull"), running, RECIPE, [], settings()
    )
    assert row.status == "failed"
    assert row.last_error is not None
    assert SECRET_LEAK not in row.last_error
    assert row.images == [service.image for service in RECIPE.services]


async def test_a_failed_app_cannot_be_started() -> None:
    with pytest.raises(Refused, match="Only a stopped app can be started"):
        await lifecycle.start(session(), FakeDriver(), app_row("failed"), [], settings())


async def test_a_health_check_pause_waits_the_seconds_given(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waited: list[float] = []

    async def fake_sleep(seconds: float) -> None:
        waited.append(seconds)

    monkeypatch.setattr(lifecycle.asyncio, "sleep", fake_sleep)
    await lifecycle._pause(2.5)
    assert waited == [2.5]


def test_the_prefix_comes_from_the_container_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CONTAINER_NAME_PREFIX", "acme-")
    plan.prefix.cache_clear()
    try:
        assert plan.prefix() == "acme-"
    finally:
        plan.prefix.cache_clear()


def test_two_catalogue_rows_with_one_slug_are_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = {
        "slug": "same",
        "name": "Same",
        "group": "customers_support",
        "licence": "MIT",
        "source": "https://example.com/same",
        "what": "A tool.",
    }
    file = tmp_path / "catalogue.json"
    file.write_text(json.dumps([row, row]), encoding="utf-8")
    monkeypatch.setattr(catalogue, "FILE", file)
    with pytest.raises(ValueError, match="same slug"):
        catalogue.apps.__wrapped__()
