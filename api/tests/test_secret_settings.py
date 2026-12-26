"""A platform setting written as secret://name is read from the secrets platform at start."""

import asyncio
import traceback
from collections.abc import Iterator
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from app import secrets
from app.config import Settings as AppSettings
from app.main import create_app
from app.platforms import PlatformSettings, gcp


class Settings(PlatformSettings):
    mail_key: SecretStr
    mail_from: str = "a@example.com"


class Store:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.asked: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.asked.append(request.url.path)
        body = {"data": {"data": {"value": "test-mail-key", "other": "test-other", "n": 7}}}
        return httpx.Response(self.status, json=body)


@pytest.fixture(autouse=True)
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("SECRETS_PROVIDER", "vault")
    monkeypatch.setenv("VAULT_ADDR", "https://vault.example.com")
    monkeypatch.setenv("VAULT_TOKEN", "test-token")
    secrets.value.cache_clear()
    yield
    secrets.value.cache_clear()


def use(monkeypatch: pytest.MonkeyPatch, store: Store) -> None:
    real = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient", lambda **more: real(transport=httpx.MockTransport(store), **more)
    )


def test_a_secret_is_read_once_and_a_plain_value_is_left(monkeypatch: pytest.MonkeyPatch) -> None:
    store = Store()
    use(monkeypatch, store)
    monkeypatch.setenv("MAIL_KEY", "secret://app/mail")
    for _ in range(2):
        settings = Settings.read()
        assert settings.mail_key.get_secret_value() == "test-mail-key"
        assert settings.mail_from == "a@example.com"
    assert store.asked == ["/v1/secret/data/app/mail"]


def test_a_secret_can_be_named_in_the_env_file_and_name_a_field(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, Store())
    Path(".env").write_text("MAIL_KEY=secret://app/mail#other\n")
    assert Settings.read().mail_key.get_secret_value() == "test-other"


async def test_it_also_works_while_an_event_loop_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    use(monkeypatch, Store())
    monkeypatch.setenv("MAIL_KEY", "secret://app/mail")
    await asyncio.sleep(0)
    assert Settings.read().mail_key.get_secret_value() == "test-mail-key"


@pytest.mark.parametrize(
    ("changes", "status", "reason"),
    [
        ({}, 403, "HashiCorp Vault HTTP 403"),
        ({"SECRETS_PROVIDER": ""}, 200, "Set SECRETS_PROVIDER"),
        ({"SECRETS_PROVIDER": "nothing"}, 200, "no secrets platform"),
        ({"VAULT_TOKEN": ""}, 200, "VAULT_TOKEN"),
        ({"VAULT_TOKEN": "secret://token"}, 200, "cannot itself be"),
        ({"MAIL_KEY": "secret://app/mail#missing"}, 200, "HashiCorp Vault HTTP 200 no_such_field"),
        ({"MAIL_KEY": "secret://app/mail#n"}, 200, "no_such_field"),
    ],
)
def test_a_secret_that_cannot_be_read_stops_the_start_and_names_the_setting(
    changes: dict[str, str], status: int, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    use(monkeypatch, Store(status))
    for name, value in {"MAIL_KEY": "secret://app/mail", **changes}.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(secrets.SecretError) as caught:
        Settings.read()
    message = str(caught.value)
    assert message.startswith("MAIL_KEY could not be read from the secrets platform")
    assert reason in message
    for private in ("test-token", "test-mail-key", "test-other"):
        assert private not in message


def test_the_api_reads_every_payment_platforms_secrets_at_start(
    settings: AppSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Not the chosen platform, but one whose old subscriptions the app still asks about.
    use(monkeypatch, Store(503))
    monkeypatch.setenv("STRIPE_SECRET_KEY", "secret://stripe")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "test-webhook")
    with pytest.raises(secrets.SecretError, match="STRIPE_SECRET_KEY"):
        create_app(settings.model_copy(update={"payments_provider": None}))


def test_a_setting_that_names_a_file_never_shows_a_key_put_in_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    use(monkeypatch, Store())
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "secret://app/mail")
    path = gcp.Settings.read().google_application_credentials
    with pytest.raises(ValueError, match="does not name a readable") as caught:
        gcp.read_account(path)
    assert "test-mail-key" not in "".join(traceback.format_exception(caught.value))
