"""The app's own wiring: an unexpected error is captured when error capture is on, the mail server
is closed when the app shuts down, and the store is mounted with its container driver when the
store and the container switches are both on."""

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr

from app import main
from app.cloud.containers.driver import ContainerDriver
from app.config import Settings
from app.mailserver import start as mail_start
from app.store.settings_store import StoreSettings

KEY = "store_key_for_tests_only"


async def test_unexpected_error_is_captured_when_error_capture_is_on(
    app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[tuple[str, str]] = []

    async def record(sessions: object, conf: object, route: str, error: Exception) -> None:
        captured.append((route, type(error).__name__))

    monkeypatch.setattr(main.error_capture, "capture_crash", record)
    settings.errors_enabled = True

    @app.get("/captured-boom")
    async def boom() -> None:
        raise RuntimeError("secret detail")

    transport = ASGITransport(app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/captured-boom")
    assert response.status_code == 500
    assert response.json() == {"detail": "Something went wrong. Try again."}
    assert captured == [("/captured-boom", "RuntimeError")]


async def test_mail_server_is_closed_when_the_app_shuts_down(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    closed: list[str] = []

    class Running:
        async def close(self) -> None:
            closed.append("closed")

    async def begin(sessions: object) -> Running:
        return Running()

    monkeypatch.setattr(mail_start, "begin", begin)
    async with app.router.lifespan_context(app):
        assert closed == []
    assert closed == ["closed"]


def _store_app(settings: Settings, monkeypatch: pytest.MonkeyPatch, containers: str) -> FastAPI:
    settings.assistant_enabled = True
    settings.assistant_owner_email = "owner@example.com"
    monkeypatch.setattr(
        main,
        "store_settings",
        lambda: StoreSettings(store_enabled=True, store_key=SecretStr(KEY)),
    )
    monkeypatch.setenv("CLOUD_RUN_CONTAINERS", containers)
    return main.create_app(settings)


def test_store_is_mounted_with_its_container_driver_when_both_switches_are_on(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _store_app(settings, monkeypatch, "true")
    paths = list(app.openapi()["paths"])
    assert any(path.startswith("/api/store") for path in paths)
    assert isinstance(app.state.container_driver, ContainerDriver)


def test_store_is_mounted_without_a_container_driver_when_containers_are_off(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _store_app(settings, monkeypatch, "false")
    paths = list(app.openapi()["paths"])
    assert any(path.startswith("/api/store") for path in paths)
    assert not hasattr(app.state, "container_driver")
