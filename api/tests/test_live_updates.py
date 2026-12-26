"""Who may listen, what is published and when. A failure to publish never fails a request."""

from collections.abc import Mapping
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient, MockTransport
from live_fake import Signing, Silent, use
from test_billing import (
    KEY_ID,
    KEY_SECRET,
    PLAN,
    SECRET,
    FakeRazorpay,
    deliver,
    signup,
    stored_user,
    subscribe,
)
from test_files import FakeStorage, sign_up, use_rustfs

from app import live as live_module
from app.config import Settings
from app.main import create_app
from app.platforms import PlatformError
from app.platforms.realtime.pusher import Pusher
from app.platforms.storage import Info


def pusher_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PUSHER_APP_ID", "1")
    monkeypatch.setenv("PUSHER_KEY", "test-key")
    monkeypatch.setenv("PUSHER_SECRET", "test-secret")
    monkeypatch.setenv("PUSHER_URL", "http://127.0.0.1:1")


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    pusher_settings(monkeypatch)
    use_rustfs(monkeypatch)
    monkeypatch.setenv("RAZORPAY_KEY_ID", KEY_ID)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", KEY_SECRET)
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("RAZORPAY_PLAN_ID", PLAN)
    settings.realtime_provider = "pusher"
    settings.storage_provider = "rustfs"
    return settings


async def me(client: AsyncClient) -> str:
    return (await client.get("/api/auth/me")).json()["id"]


def test_the_chosen_platform_is_connected(app: FastAPI) -> None:
    assert isinstance(app.state.live.platform, Pusher)


async def test_off_until_a_platform_is_chosen(settings: Settings) -> None:
    off = create_app(settings.model_copy(update={"realtime_provider": None}))
    async with AsyncClient(transport=ASGITransport(off), base_url="http://test") as client:
        assert (await client.get("/api/config")).json()["realtime"] is False
        assert (await client.get("/api/realtime")).status_code == 404
        assert (await client.post("/api/realtime/auth", json={})).status_code == 404
    assert off.state.live.platform is None
    await off.state.live.changed(uuid4(), "files", uuid4())


async def test_config_says_it_is_on(client: AsyncClient) -> None:
    assert (await client.get("/api/config")).json()["realtime"] is True


async def test_listening_needs_a_session(client: AsyncClient) -> None:
    assert (await client.get("/api/realtime")).status_code == 401
    body = {"socket_id": "1.2", "channel_name": "private-user-1"}
    assert (await client.post("/api/realtime/auth", json=body)).status_code == 401


async def test_a_user_gets_and_signs_only_their_own_channel(
    app: FastAPI, client: AsyncClient
) -> None:
    await sign_up(client)
    other = await me(client)
    await sign_up(client, "bob@example.com")
    mine = f"private-user-{await me(client)}"
    given = (await client.get("/api/realtime")).json()
    assert given["channel"] == mine
    assert given["url"].startswith("ws://127.0.0.1:1/app/test-key?")
    assert "test-secret" not in str(given)

    signed = await client.post(
        "/api/realtime/auth", json={"socket_id": "12.34", "channel_name": mine}
    )
    assert signed.status_code == 200
    assert signed.json()["auth"].startswith("test-key:")

    for channel in (
        f"private-user-{other}",
        mine.removeprefix("private-"),
        f"presence-user-{await me(client)}",
        f"private-encrypted-user-{await me(client)}",
        f"{mine} ",
        "public-room",
    ):
        refused = await client.post(
            "/api/realtime/auth", json={"socket_id": "12.34", "channel_name": channel}
        )
        assert refused.status_code == 403, channel


@pytest.mark.parametrize("socket_id", ["", "12", "12.34:private-user-x", "12.34\n", "a.b"])
async def test_a_socket_id_of_another_shape_is_refused(client: AsyncClient, socket_id: str) -> None:
    await sign_up(client)
    body = {"socket_id": socket_id, "channel_name": f"private-user-{await me(client)}"}
    assert (await client.post("/api/realtime/auth", json=body)).status_code == 422


async def test_a_platform_with_tokens_has_nothing_to_sign(
    app: FastAPI, client: AsyncClient
) -> None:
    use(app, Silent())
    await sign_up(client)
    body = {"socket_id": "1.2", "channel_name": f"private-user-{await me(client)}"}
    assert (await client.post("/api/realtime/auth", json=body)).status_code == 404


async def test_another_site_cannot_ask_for_a_signature(client: AsyncClient) -> None:
    response = await client.post(
        "/api/realtime/auth", json={}, headers={"Origin": "https://evil.example"}
    )
    assert response.status_code == 403


async def upload(client: AsyncClient, storage: FakeStorage) -> str:
    body = {"name": "secret plan.txt", "size": 3, "type": "text/plain"}
    started = (await client.post("/api/files", json=body)).json()
    key = started["upload"]["url"].removeprefix("https://storage.test/").partition("?")[0]
    storage.objects[key] = Info(3, "text/plain")
    return started["file"]["id"]


async def test_files_publish_after_the_change_with_only_a_kind_and_an_id(
    app: FastAPI, client: AsyncClient
) -> None:
    platform = use(app, Signing())
    storage = app.state.storage = FakeStorage()
    await sign_up(client)
    user = await me(client)
    file_id = await upload(client, storage)
    assert platform.sent == []
    assert (await client.post(f"/api/files/{file_id}/finish")).status_code == 200
    assert (await client.delete(f"/api/files/{file_id}")).status_code == 204
    event = (f"private-user-{user}", "changed", {"kind": "files", "id": file_id})
    assert platform.sent == [event, event]


@pytest.mark.parametrize("fault", [PlatformError("Fake", 500), RuntimeError("boom"), "hang"])
async def test_a_failed_publish_does_not_fail_the_request(
    app: FastAPI,
    client: AsyncClient,
    fault: Exception | str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(live_module, "TIMEOUT", 0.05)
    platform = use(app, Silent())
    if isinstance(fault, Exception):
        platform.error = fault
    else:
        platform.hang = True
    storage = app.state.storage = FakeStorage()
    await sign_up(client)
    file_id = await upload(client, storage)
    assert (await client.post(f"/api/files/{file_id}/finish")).status_code == 200
    assert "Live update not sent" in caplog.text
    assert file_id not in caplog.text and "boom" not in caplog.text


async def test_a_payment_webhook_publishes_the_account_after_the_commit(
    app: FastAPI, client: AsyncClient
) -> None:
    plans: list[str] = []

    class AtCommit(Silent):
        async def publish(self, channel: str, event: str, data: Mapping[str, str]) -> None:
            # Another connection, so only what is committed is seen.
            plans.append((await stored_user(app)).plan)
            await super().publish(channel, event, data)

    platform = use(app, AtCommit())
    razorpay = FakeRazorpay()
    razorpay.add("active")
    app.state.http = AsyncClient(transport=MockTransport(razorpay.handle))
    await signup(client)
    await subscribe(app)
    assert (await deliver(client)).status_code == 204
    user = str((await stored_user(app)).id)
    assert platform.sent == [(f"private-user-{user}", "changed", {"kind": "account", "id": user})]
    assert plans == ["pro"]
    # A webhook about nobody here publishes nothing.
    assert (await deliver(client, subscription_id="sub_unknown")).status_code == 204
    assert len(platform.sent) == 1
