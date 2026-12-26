"""The features that are off until their <FEATURE>_PROVIDER setting names a platform."""

import pytest

from app.config import Settings
from app.main import create_app
from app.platforms.contacts.loops import Loops
from app.platforms.push.web_push import WebPush
from app.platforms.search.meilisearch import Meilisearch
from app.platforms.search.postgres import PostgresSearch
from app.platforms.vectors.postgres import PostgresVectors
from app.platforms.vectors.qdrant import Qdrant


@pytest.fixture(autouse=True)
def nothing_chosen(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("CONTACTS_PROVIDER", "PUSH_PROVIDER", "VECTORS_PROVIDER", "SEARCH_PROVIDER"):
        monkeypatch.delenv(name, raising=False)


def test_contacts_are_off_until_a_platform_is_named(settings: Settings) -> None:
    assert create_app(settings).state.contacts is None


def test_contacts_connect_the_named_platform(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LOOPS_API_KEY", "test-key")
    app = create_app(settings.model_copy(update={"contacts_provider": "loops"}))
    assert isinstance(app.state.contacts, Loops)


def test_push_is_off_until_a_platform_is_named(settings: Settings) -> None:
    assert create_app(settings).state.push is None


def test_push_connects_the_named_platform(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "A" * 42 + "E")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:owner@example.com")
    app = create_app(settings.model_copy(update={"push_provider": "web_push"}))
    assert isinstance(app.state.push, WebPush)


def test_search_is_off_until_a_platform_is_named(settings: Settings) -> None:
    assert create_app(settings).state.search is None


def test_search_connects_our_own_or_the_named_platform(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = create_app(settings.model_copy(update={"search_provider": "postgres"}))
    assert isinstance(own.state.search, PostgresSearch)
    monkeypatch.setenv("MEILISEARCH_URL", "https://search.test")
    monkeypatch.setenv("MEILISEARCH_API_KEY", "test-key")
    monkeypatch.setenv("MEILISEARCH_INDEX", "test-index")
    app = create_app(settings.model_copy(update={"search_provider": "meilisearch"}))
    assert isinstance(app.state.search, Meilisearch)


def test_vectors_are_off_until_a_platform_is_named(settings: Settings) -> None:
    assert create_app(settings).state.vectors is None


def test_vectors_connects_our_own_or_the_named_platform(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = create_app(settings.model_copy(update={"vectors_provider": "postgres"}))
    assert isinstance(own.state.vectors, PostgresVectors)
    monkeypatch.setenv("QDRANT_URL", "https://vectors.test")
    monkeypatch.setenv("QDRANT_API_KEY", "test-key")
    monkeypatch.setenv("QDRANT_COLLECTION", "test-index")
    app = create_app(settings.model_copy(update={"vectors_provider": "qdrant"}))
    assert isinstance(app.state.vectors, Qdrant)
