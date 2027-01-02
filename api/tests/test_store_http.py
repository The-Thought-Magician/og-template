"""The store's routes with a real database and a fake container driver: the catalogue pages, the
installed list, each action on one install, the owner check, and the plain refusals.

The owner check is a dependency that has already passed by the time a route runs, so the routes
are called with no user. Health waits are skipped. No Docker, no server.
"""

import uuid
from collections.abc import Iterator
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException, Response
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr
from sqlalchemy import select
from starlette.requests import Request

from app.models import User
from app.store import lifecycle, routes
from app.store.catalogue import listing
from app.store.refusal import Refused
from app.store.settings_store import StoreSettings
from app.store.tables_store import StoreApp
from tests.test_store_lifecycle import KEY, RECIPE, FakeDriver, app_row

OWNER_EMAIL = "ada@example.com"
OWNER = User(email=OWNER_EMAIL)


async def no_pause(seconds: float) -> None:
    return None


class StubDriver(FakeDriver):
    """The fake driver, with the close call the app makes when it shuts down."""

    async def aclose(self) -> None:
        return None


@pytest.fixture
def store_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """The store is on with a key, listmonk has RECIPE, and health waits are skipped."""
    monkeypatch.setattr(
        routes,
        "store_settings",
        lambda: StoreSettings(store_enabled=True, store_key=SecretStr(KEY)),
    )
    monkeypatch.setattr(routes, "recipe_for", lambda slug: RECIPE if slug == "listmonk" else None)
    monkeypatch.setattr(lifecycle, "_pause", no_pause)
    yield


def request_for(app: FastAPI) -> Request:
    """A real request whose app is `app`, so the driver is read from its state."""
    return Request({"type": "http", "app": app})


async def insert(app: FastAPI, status: str) -> uuid.UUID:
    row = app_row(status=status)
    async with app.state.sessions.begin() as session:
        session.add(row)
    return row.id


async def stored(app: FastAPI, row_id: uuid.UUID) -> StoreApp:
    async with app.state.sessions() as session:
        row = await session.scalar(select(StoreApp).where(StoreApp.id == row_id))
    assert row is not None
    return row


async def test_a_catalogue_page_is_cut_and_names_the_next_slug(app: FastAPI) -> None:
    page = await routes.catalogue_page(OWNER, group=None, q=None, after=None, limit=2)
    _, expected_next = listing(None, None, None, 2)
    assert len(page.apps) == 2
    assert page.next == expected_next == page.apps[-1].slug


async def test_an_unknown_group_in_the_catalogue_is_422(app: FastAPI) -> None:
    with pytest.raises(HTTPException) as refused:
        await routes.catalogue_page(OWNER, group="nope", q=None, after=None, limit=2)
    assert refused.value.status_code == 422


async def test_an_app_with_no_recipe_is_shown_with_its_reason(app: FastAPI) -> None:
    unlisted = next(
        item for item in listing(None, None, None, 100)[0] if routes.recipe_for(item.slug) is None
    )
    out = await routes.catalogue_one(unlisted.slug, OWNER)
    assert out.installable is False
    assert out.why


async def test_an_unknown_app_in_the_catalogue_is_404(app: FastAPI) -> None:
    with pytest.raises(HTTPException) as missing:
        await routes.catalogue_one("no-such-app", OWNER)
    assert missing.value.status_code == 404


async def test_the_installed_list_shows_the_live_installs_only(app: FastAPI) -> None:
    await insert(app, status="running")
    await insert(app, status="removed")
    async with app.state.sessions() as session:
        page = await routes.installed(OWNER, session)
    assert [item.status for item in page.apps] == ["running"]


async def test_installing_an_unknown_app_is_404(app: FastAPI, store_on: None) -> None:
    async with app.state.sessions() as session:
        with pytest.raises(HTTPException) as missing:
            await routes.install_app(
                routes.NewInstall(slug="no-such-app"), OWNER, session, request_for(app)
            )
    assert missing.value.status_code == 404


async def test_installing_an_app_with_no_recipe_is_refused_in_plain_words(
    app: FastAPI, store_on: None
) -> None:
    unlisted = next(
        item for item in listing(None, None, None, 100)[0] if routes.recipe_for(item.slug) is None
    )
    async with app.state.sessions() as session:
        with pytest.raises(Refused) as refused:
            await routes.install_app(
                routes.NewInstall(slug=unlisted.slug), OWNER, session, request_for(app)
            )
    assert refused.value.message == routes.NOT_YET


async def test_installing_an_app_that_is_already_live_is_refused(
    app: FastAPI, store_on: None
) -> None:
    await insert(app, status="running")
    async with app.state.sessions() as session:
        with pytest.raises(Refused) as refused:
            await routes.install_app(
                routes.NewInstall(slug="listmonk"), OWNER, session, request_for(app)
            )
    assert refused.value.message == lifecycle.TAKEN


async def test_an_install_is_made_and_shown_with_its_first_login_note(
    app: FastAPI, store_on: None
) -> None:
    app.state.container_driver = StubDriver()
    async with app.state.sessions() as session:
        made = await routes.install_app(
            routes.NewInstall(slug="listmonk"), OWNER, session, request_for(app)
        )
    assert made.slug == "listmonk"
    assert made.status == "running"
    assert made.first_login == RECIPE.first_login
    assert made.addresses[0].label == routes.FRONT_LABEL


async def test_the_passwords_of_a_stored_install_are_shown_with_no_store_header(
    app: FastAPI, store_on: None
) -> None:
    row_id = await insert(app, status="running")
    response = Response()
    async with app.state.sessions() as session:
        out = await routes.reveal_secrets(row_id, OWNER, session, response)
    assert out.secrets == {"APP_SECRET": "s1", "DB_PASSWORD": "s2"}
    assert response.headers["cache-control"] == "no-store"


async def test_stopping_an_install_moves_it_to_stopped(app: FastAPI, store_on: None) -> None:
    app.state.container_driver = StubDriver()
    row_id = await insert(app, status="running")
    async with app.state.sessions() as session:
        out = await routes.stop_app(row_id, OWNER, session, request_for(app))
    assert out.status == "stopped"
    assert (await stored(app, row_id)).status == "stopped"


async def test_starting_an_install_moves_it_to_running(app: FastAPI, store_on: None) -> None:
    app.state.container_driver = StubDriver()
    row_id = await insert(app, status="stopped")
    async with app.state.sessions() as session:
        out = await routes.start_app(row_id, OWNER, session, request_for(app))
    assert out.status == "running"


async def test_updating_an_install_recreates_it_from_the_recipe(
    app: FastAPI, store_on: None
) -> None:
    app.state.container_driver = StubDriver()
    row_id = await insert(app, status="running")
    async with app.state.sessions() as session:
        out = await routes.update_app(row_id, OWNER, session, request_for(app))
    assert out.status == "running"
    assert out.images == [service.image for service in RECIPE.services]


async def test_removing_an_install_keeps_its_row_as_removed(app: FastAPI, store_on: None) -> None:
    app.state.container_driver = StubDriver()
    row_id = await insert(app, status="stopped")
    async with app.state.sessions() as session:
        out = await routes.remove_app(row_id, OWNER, session, request_for(app))
    assert out.status == "removed"


async def test_an_action_on_a_missing_install_is_404(app: FastAPI, store_on: None) -> None:
    missing = uuid.uuid4()
    async with app.state.sessions() as session:
        with pytest.raises(HTTPException) as gone:
            await routes.stop_app(missing, OWNER, session, request_for(app))
    assert gone.value.status_code == 404


async def test_only_the_owner_sees_the_store_while_it_is_on(
    app: FastAPI, monkeypatch: pytest.MonkeyPatch, store_on: None
) -> None:
    settings = app.state.settings
    settings.assistant_enabled = True
    settings.assistant_owner_email = OWNER_EMAIL
    token = "session-token"

    async def as_owner(session: object, _token: object) -> SimpleNamespace:
        return SimpleNamespace(email=OWNER_EMAIL, email_confirmed_at=object())

    async def as_a_stranger(session: object, _token: object) -> SimpleNamespace:
        return SimpleNamespace(email="bob@example.com", email_confirmed_at=object())

    async def signed_out(session: object, _token: object) -> SimpleNamespace:
        raise HTTPException(401, "Sign in")

    monkeypatch.setattr(routes, "current_user", as_owner)
    assert await routes.visible_to(app.state.sessions, settings, token) is True
    monkeypatch.setattr(routes, "current_user", as_a_stranger)
    assert await routes.visible_to(app.state.sessions, settings, token) is False
    monkeypatch.setattr(routes, "current_user", signed_out)
    assert await routes.visible_to(app.state.sessions, settings, token) is False
    settings.assistant_owner_email = None
    assert await routes.visible_to(app.state.sessions, settings, token) is False


async def test_a_refusal_in_a_route_is_a_plain_sentence_with_its_status() -> None:
    routed = FastAPI()
    routes.register(routed)

    @routed.get("/refuse")
    async def refuse() -> None:
        raise Refused("Not today.", status=422)

    async with AsyncClient(transport=ASGITransport(routed), base_url="http://test") as client:
        response = await client.get("/refuse")
    assert response.status_code == 422
    assert response.json() == {"detail": "Not today."}
