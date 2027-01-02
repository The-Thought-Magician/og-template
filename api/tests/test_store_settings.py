"""Store settings: off by default, and a key is required once the store is on."""

from pathlib import Path

import pytest
from pydantic import SecretStr, ValidationError

from app.store.settings_store import StoreSettings


@pytest.fixture(autouse=True)
def no_store_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """No store setting comes from the environment, or from a .env file in the folder the test
    runs in: the test runs in an empty folder."""
    for name in ("STORE_ENABLED", "STORE_KEY", "STORE_MAX_INSTALLS", "STORE_MEMORY_MB"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)


def test_the_store_is_off_by_default() -> None:
    settings = StoreSettings()
    assert settings.store_enabled is False
    assert settings.store_max_installs == 3
    assert settings.store_memory_mb == 4096
    assert settings.store_first_port == 20000


def test_the_store_cannot_be_on_without_a_key() -> None:
    with pytest.raises(ValidationError, match="STORE_KEY"):
        StoreSettings(store_enabled=True)


def test_the_store_is_on_with_a_key() -> None:
    settings = StoreSettings(store_enabled=True, store_key=SecretStr("k" * 32))
    assert settings.store_enabled is True
    assert settings.store_key.get_secret_value() == "k" * 32


def test_limits_outside_their_range_are_refused() -> None:
    with pytest.raises(ValidationError):
        StoreSettings(store_max_installs=0)
    with pytest.raises(ValidationError):
        StoreSettings(store_first_port=80)
