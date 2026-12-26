"""What /api/config tells the browser about the browser platforms. No database is used."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.browser import public_settings
from app.config import Settings
from app.main import create_app
from app.platforms import PlatformError
from app.platforms.storage import Upload


@pytest.fixture(autouse=True)
def empty_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)


def test_public_settings_come_from_the_environment_and_the_env_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Path(".env").write_text("PUBLIC_A=from-file\nPUBLIC_B=from-file\nOTHER=x\nPUBLIC_C=\n")
    monkeypatch.setenv("PUBLIC_B", "from-environment")
    assert public_settings() == {"PUBLIC_A": "from-file", "PUBLIC_B": "from-environment"}


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("PUBLIC_KEY", "sk_test-key"),
        ("PUBLIC_KEY", "sk-ant-test-key"),
        ("PUBLIC_KEY", "phx_test-key"),
        ("PUBLIC_KEY", "ES_test-key"),
        ("PUBLIC_DSN", "https://test-key:test-secret@errors.example.com/1"),
        ("PUBLIC_CLIENT_SECRET", "test-value"),
        ("PUBLIC_MAPBOX_ACCESS_TOKEN", "sk.test-key"),
        ("PUBLIC_FLAGSMITH_ENVIRONMENT_KEY", "ser.test-key"),
        ("PUBLIC_RADAR_PUBLISHABLE_KEY", "prj_live_sk_test-key"),
        ("PUBLIC_LAUNCHDARKLY_CLIENT_SIDE_ID", "sdk-test-key"),
        ("PUBLIC_DEVCYCLE_CLIENT_KEY", "dvc_server_test-key"),
    ],
)
def test_a_secret_is_never_sent_to_a_browser(
    name: str, value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(name, value)
    with pytest.raises(ValueError, match=name) as caught:
        public_settings()
    assert value not in str(caught.value)


def test_keys_that_are_meant_for_browsers_are_published(monkeypatch: pytest.MonkeyPatch) -> None:
    public = {
        "PUBLIC_MAPBOX_ACCESS_TOKEN": "pk.test-key",
        "PUBLIC_FLAGSMITH_ENVIRONMENT_KEY": "test-key",
        "PUBLIC_RADAR_PUBLISHABLE_KEY": "prj_live_pk_test-key",
        "PUBLIC_LAUNCHDARKLY_CLIENT_SIDE_ID": "test-id",
        "PUBLIC_DEVCYCLE_CLIENT_KEY": "dvc_client_test-key",
        "PUBLIC_GROWTHBOOK_CLIENT_KEY": "sdk-test-key",
        "PUBLIC_UNLEASH_FRONTEND_TOKEN": "default:development.test-key",
        "PUBLIC_PLAUSIBLE_DOMAIN": "sk.example.com",
    }
    for name, value in public.items():
        monkeypatch.setenv(name, value)
    assert public_settings() == public


def test_a_secret_stops_the_start(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUBLIC_KEY", "sk_test-key")
    with pytest.raises(ValueError, match="PUBLIC_KEY"):
        create_app(settings)


@asynccontextmanager
async def serving(settings: Settings, **state: object) -> AsyncIterator[AsyncClient]:
    app = create_app(settings)
    for name, value in state.items():
        setattr(app.state.browser, name, value)
    async with AsyncClient(transport=ASGITransport(app), base_url="http://test") as client:
        yield client


async def test_config_names_the_chosen_platforms(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PUBLIC_UMAMI_WEBSITE_ID", "test-site")
    monkeypatch.setenv("TURNSTILE_SECRET_KEY", "test-secret")
    chosen = settings.model_copy(
        update={
            "analytics_provider": "umami",
            "captcha_provider": "turnstile",
            "video_provider": "own",
            "maps_provider": "own",
            "flags_provider": "own",
            "content_provider": "own",
            "scheduling_provider": "calendly",
            "forms_provider": "tally",
            "comments_provider": "giscus",
        }
    )
    async with serving(chosen) as client:
        body = (await client.get("/api/config")).json()
    assert body["platforms"] == {
        "analytics": "umami",
        "captcha": "turnstile",
        "video": "own",
        "maps": "own",
        "flags": "own",
        "content": "own",
        "scheduling": "calendly",
        "forms": "tally",
        "comments": "giscus",
    }
    assert body["settings"] == {"PUBLIC_UMAMI_WEBSITE_ID": "test-site"}
    assert body["connect_sites"] == []


class Storage:
    def __init__(self) -> None:
        self.asked = 0

    async def upload_address(
        self, key: str, size: int, content_type: str, expires: timedelta
    ) -> Upload:
        self.asked += 1
        if self.asked == 1:
            raise PlatformError("Storage", 500)
        return Upload(f"https://bucket.example.com:9000/{key}?signature=test", {})


class Live:
    def user_channel(self, user_id: str) -> str:
        return f"private-{user_id}"

    async def connection(self, channel: str) -> dict[str, str]:
        return {"url": f"wss://live.example.com/socket?channel={channel}"}


async def test_config_names_where_uploads_and_live_updates_go(settings: Settings) -> None:
    storage = Storage()
    async with serving(settings, storage=storage, live=Live()) as client:
        first = (await client.get("/api/config")).json()["connect_sites"]
        second = (await client.get("/api/config")).json()["connect_sites"]
        third = (await client.get("/api/config")).json()["connect_sites"]
    assert first == ["wss://live.example.com"]
    assert second == third == ["https://bucket.example.com:9000", "wss://live.example.com"]
    # An address that was found is kept, so the platform is not asked for every page.
    assert storage.asked == 2
