"""The features that are off until their <FEATURE>_PROVIDER setting names a platform."""

import pytest

from app.config import Settings
from app.main import create_app
from app.platforms.contacts.loops import Loops


@pytest.fixture(autouse=True)
def nothing_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CONTACTS_PROVIDER", raising=False)


def test_contacts_are_off_until_a_platform_is_named(settings: Settings) -> None:
    assert create_app(settings).state.contacts is None


def test_contacts_connect_the_named_platform(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOOPS_API_KEY", "test-key")
    app = create_app(settings.model_copy(update={"contacts_provider": "loops"}))
    assert isinstance(app.state.contacts, Loops)
