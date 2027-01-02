"""The store's locks: a lock not free in time is a plain refusal, and installs share one lock.

The routes are called as plain functions with a fake session. No database, no server.
"""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from uuid import uuid4

import pytest
from fastapi import HTTPException, Request, Response
from pydantic import SecretStr
from sqlalchemy.exc import OperationalError

from app.assistant.access import Owner
from app.db import Session
from app.store import catalogue, lifecycle, plan, recipes, routes
from app.store.recipe_types import Recipe, Secret, Service
from app.store.refusal import Refused
from app.store.settings_store import StoreSettings
from app.store.tables_store import StoreApp

KEY = "k" * 32
TWO = Recipe(
    slug="listmonk",
    front="app",
    second="db",
    second_label="Database console",
    first_login="Open the address above and create the first account.",
    secrets=(Secret("APP_SECRET"),),
    services=(
        Service(name="app", image="a/b:1", port=9000),
        Service(name="db", image="a/c:1", port=8080),
    ),
)


class LockError(Exception):
    sqlstate = "55P03"  # PostgreSQL: a lock was not free in time


class OtherError(Exception):
    sqlstate = "08006"  # PostgreSQL: connection failure


class FakeResult:
    def __init__(self, row: object = None) -> None:
        self.row = row

    def scalar_one_or_none(self) -> object:
        return self.row


class FakeSession:
    def __init__(self, fail_with: Exception | None = None, row: object = None) -> None:
        self.statements: list[object] = []
        self.fail_with = fail_with
        self.row = row

    async def execute(self, statement: object, *args: object, **kwargs: object) -> FakeResult:
        self.statements.append(statement)
        if self.fail_with is not None and statement is not routes.LOCK_WAIT:
            raise self.fail_with
        return FakeResult(self.row)


def lock_error() -> OperationalError:
    return OperationalError("SELECT 1", {}, LockError("canceling statement: lock timeout"))


async def test_a_lock_is_given_a_time_limit_before_it_is_taken() -> None:
    session = FakeSession()
    await routes.take_store_lock(cast(Session, session))
    assert session.statements == [routes.LOCK_WAIT, routes.STORE_LOCK]


async def test_a_lock_not_free_in_time_is_a_plain_refusal() -> None:
    session = FakeSession(fail_with=lock_error())
    with pytest.raises(Refused, match="busy") as caught:
        await routes.take_store_lock(cast(Session, session))
    assert caught.value.status == 409
    assert caught.value.message == lifecycle.BUSY_SENTENCE


async def test_a_row_lock_not_free_in_time_is_a_plain_refusal() -> None:
    session = FakeSession(fail_with=lock_error())
    with pytest.raises(Refused, match="busy"):
        await routes.one(cast(Session, session), uuid4())


async def test_another_database_error_is_not_turned_into_a_refusal() -> None:
    session = FakeSession(fail_with=OperationalError("SELECT 1", {}, OtherError("lost")))
    with pytest.raises(OperationalError):
        await routes.take_store_lock(cast(Session, session))


async def test_a_missing_row_is_not_found() -> None:
    with pytest.raises(HTTPException) as caught:
        await routes.one(cast(Session, FakeSession(row=None)), uuid4())
    assert caught.value.status_code == 404


async def test_an_install_without_a_recipe_is_refused_before_any_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recipes, "RECIPES", {})
    session = FakeSession()
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    body = routes.NewInstall(slug="listmonk")
    with pytest.raises(Refused, match="cannot be installed") as caught:
        await routes.install_app(
            body, cast(Owner, None), cast(Session, session), cast(Request, request)
        )
    assert caught.value.status == 409
    assert session.statements == []


class Scalars:
    def __init__(self, rows: list[object]) -> None:
        self.rows = rows

    def all(self) -> list[object]:
        return self.rows

    def one_or_none(self) -> object:
        return self.rows[0] if self.rows else None


class RichSession(FakeSession):
    """Enough of a session for the install and the passwords calls: rows come from a list."""

    def __init__(self, rows: list[object] | None = None) -> None:
        super().__init__()
        self.rows = rows or []

    async def scalars(self, statement: object) -> Scalars:
        return Scalars(self.rows)

    async def scalar(self, statement: object) -> None:
        return None

    async def refresh(self, row: object) -> None:
        return None


def make_row(**changes: object) -> StoreApp:
    values: dict[str, object] = {
        "id": uuid4(),
        "slug": "listmonk",
        "name": "Listmonk",
        "status": "running",
        "services": ["store-listmonk-app", "store-listmonk-db"],
        "volumes": ["store-listmonk-data"],
        "images": ["listmonk/listmonk:v5.0.0"],
        "ports": {"app": 20000},
        "memory_mb": 768,
        "sealed_secrets": plan.seal_secrets(KEY, {"APP_SECRET": "s1"}),
        "last_error": None,
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }
    values |= changes
    return StoreApp(**values)


def settings_with_key() -> StoreSettings:
    return StoreSettings(store_enabled=True, store_key=SecretStr(KEY))


def test_an_app_that_cannot_be_installed_gives_its_reason_or_the_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recipes, "RECIPES", {})
    with_reason = next(app for app in catalogue.apps() if app.why)
    assert routes.shown_app(with_reason).why == with_reason.why
    without = next(app for app in catalogue.apps() if not app.why)
    assert routes.shown_app(without).why == routes.NOT_YET


def test_an_installable_app_gives_no_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recipes, "RECIPES", {"listmonk": TWO})
    app = catalogue.find("listmonk")
    assert app is not None
    shown = routes.shown_app(app)
    assert shown.installable is True
    assert shown.why is None


def test_the_front_and_the_second_address_are_both_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recipes, "RECIPES", {"listmonk": TWO})
    row = make_row(ports={"app": 20000, "db": 20001})
    assert routes.addresses_of(row) == [
        routes.Address(label="Open", url="http://127.0.0.1:20000"),
        routes.Address(label="Database console", url="http://127.0.0.1:20001"),
    ]


def test_a_second_address_is_left_out_while_its_port_is_not_there(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recipes, "RECIPES", {"listmonk": TWO})
    assert len(routes.addresses_of(make_row(ports={"app": 20000}))) == 1


def test_an_app_without_a_recipe_has_no_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recipes, "RECIPES", {})
    assert routes.addresses_of(make_row()) == []


async def test_the_passwords_are_shown_on_request_and_never_cached(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "store_settings", settings_with_key)
    row = make_row()
    response = Response()
    out = await routes.reveal_secrets(
        row.id, cast(Owner, None), cast(Session, RichSession([row])), response
    )
    assert out.secrets == {"APP_SECRET": "s1"}
    assert response.headers["cache-control"] == "no-store"


async def test_the_passwords_are_refused_once_the_data_and_secrets_were_erased(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "store_settings", settings_with_key)
    row = make_row(sealed_secrets=None)
    with pytest.raises(Refused, match="gone"):
        await routes.reveal_secrets(
            row.id, cast(Owner, None), cast(Session, RichSession([row])), Response()
        )


async def test_the_passwords_of_a_missing_app_are_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(routes, "store_settings", settings_with_key)
    with pytest.raises(HTTPException) as caught:
        await routes.reveal_secrets(
            uuid4(), cast(Owner, None), cast(Session, RichSession([])), Response()
        )
    assert caught.value.status_code == 404


async def test_the_install_answer_gives_the_first_login_note(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(recipes, "RECIPES", {"listmonk": TWO})
    row = make_row(ports={"app": 20000, "db": 20001})

    async def fake_install(*args: object, **kwargs: object) -> StoreApp:
        return row

    monkeypatch.setattr(lifecycle, "install", fake_install)
    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()))
    answer = await routes.install_app(
        routes.NewInstall(slug="listmonk"),
        cast(Owner, None),
        cast(Session, RichSession()),
        cast(Request, request),
    )
    assert answer.first_login == TWO.first_login
    assert answer.status == "running"
    assert [address.label for address in answer.addresses] == ["Open", "Database console"]
    assert "APP_SECRET" not in answer.model_dump_json()
