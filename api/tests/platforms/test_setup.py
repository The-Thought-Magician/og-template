import pytest

from app.config import Settings
from app.main import create_app
from app.platforms.email.outbox import Outbox
from app.platforms.email.resend import Resend


def test_development_writes_to_the_outbox(settings: Settings) -> None:
    assert isinstance(create_app(settings).state.email, Outbox)


def test_https_without_a_provider_sends_nothing(settings: Settings) -> None:
    app = create_app(settings.model_copy(update={"web_origin": "https://app.example.com"}))
    assert app.state.email is None


def test_chosen_provider_is_connected(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RESEND_API_KEY", "secret-test-key")
    chosen = settings.model_copy(
        update={"email_provider": "resend", "web_origin": "https://app.example.com"}
    )
    assert isinstance(create_app(chosen).state.email, Resend)


def test_unknown_provider_stops_the_start(settings: Settings) -> None:
    with pytest.raises(ValueError, match="no email platform called 'nope'"):
        create_app(settings.model_copy(update={"email_provider": "nope"}))


def test_missing_settings_are_named_without_values(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("RESEND_API_KEY", raising=False)
    with pytest.raises(ValueError) as caught:
        create_app(settings.model_copy(update={"email_provider": "resend"}))
    assert str(caught.value) == "Set these email settings: RESEND_API_KEY."
