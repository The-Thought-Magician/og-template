"""The Entra password step: an unknown email and a wrong password give the same answers, the same
lock and the same time; a right password clears the count. No network and no cloud are called."""

import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.auth import passwords
from app.cloud.call import Call, Request
from app.cloud.identity import azure_login, azure_pages, azure_signin
from app.cloud.identity.tables_azure import EntraUser
from app.cloud.identity.tables_azure_signin import EntraPasswordAttempt
from app.config import Settings

TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
NOW = datetime(2030, 1, 1, tzinfo=UTC)
UPN = "ann@example.test"
PASSWORD = "a long test password"
STATE = {
    "action": "/cb",
    "tenant": "t",
    "stage": "password",
    "client_id": "c",
    "redirect_uri": "https://app.test/cb",
    "state": None,
    "nonce": None,
    "login_hint": "",
    "mode": "query",
}


@pytest.fixture(autouse=True)
def three_tries(monkeypatch: pytest.MonkeyPatch) -> None:
    """Three wrong tries lock for 15 minutes; the sign-in settings are read from the environment."""
    monkeypatch.setenv("IDENTITY_AZURE_LOCK_TRIES", "3")
    monkeypatch.setenv("IDENTITY_AZURE_LOCK_MINUTES", "15")


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    return settings.model_copy(
        update={
            "cloud_secret": SecretStr("a long test secret for the identity calls"),
            "cloud_public_url": "https://cloud.test",
            "identity_azure_enabled": True,
            "identity_enabled": True,
        }
    )


@pytest.fixture
async def session(tables: None) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(TEST_DATABASE_URL)
    async with engine.connect() as connection:
        trans = await connection.begin()
        yield AsyncSession(bind=connection, expire_on_commit=False)
        await trans.rollback()
    await engine.dispose()


def _call(session: AsyncSession, settings: Settings, now: datetime = NOW) -> Call:
    request = Request("POST", "/x", "", {"host": "cloud.test"}, b"", "req-test")
    return Call(request=request, session=session, settings=settings, now=now)


async def _try(
    session: AsyncSession, settings: Settings, upn: str, password: str, now: datetime = NOW
) -> str:
    """One password try, as the answer it gives: wrong, locked, or other (a step or a refusal)."""
    response = await azure_login._password(
        _call(session, settings, now), STATE, {"username": upn, "password": password}
    )
    if response.body == azure_pages.locked().body:
        return "locked"
    return "wrong" if azure_login.WRONG_PASSWORD.encode() in response.body else "other"


async def _person(session: AsyncSession) -> None:
    session.add(
        EntraUser(
            id="u-1",
            user_principal_name=UPN,
            password_hash=passwords.hash(PASSWORD),
            created_at=NOW,
        )
    )
    await session.flush()


async def test_an_unknown_email_and_a_wrong_password_give_the_same_answers(
    session: AsyncSession, cloud_settings: Settings
) -> None:
    await _person(session)
    known = [await _try(session, cloud_settings, UPN, "wrong") for _ in range(4)]
    unknown = [await _try(session, cloud_settings, "ghost@example.test", "wrong") for _ in range(4)]
    assert known == unknown == ["wrong", "wrong", "locked", "locked"]


async def test_a_right_password_clears_the_count(
    session: AsyncSession, cloud_settings: Settings
) -> None:
    await _person(session)
    assert await _try(session, cloud_settings, UPN, "wrong") == "wrong"
    assert await _try(session, cloud_settings, UPN, "wrong") == "wrong"
    assert await _try(session, cloud_settings, UPN, PASSWORD) == "other"
    assert await _try(session, cloud_settings, UPN, "wrong") == "wrong"
    assert await _try(session, cloud_settings, UPN, "wrong") == "wrong"


async def test_the_lock_ends_after_its_minutes(
    session: AsyncSession, cloud_settings: Settings
) -> None:
    await _person(session)
    for _ in range(3):
        await _try(session, cloud_settings, UPN, "wrong")
    assert await _try(session, cloud_settings, UPN, PASSWORD) == "locked"
    later = NOW + timedelta(minutes=16)
    assert await _try(session, cloud_settings, UPN, PASSWORD, later) == "other"


async def test_a_lock_on_an_unknown_email_is_kept_as_a_count(
    session: AsyncSession, cloud_settings: Settings
) -> None:
    for _ in range(3):
        await _try(session, cloud_settings, "ghost@example.test", "wrong")
    row = await session.get(EntraPasswordAttempt, "ghost@example.test")
    assert row is not None and row.locked_until is not None


async def test_an_email_with_a_control_character_is_refused_without_a_count(
    session: AsyncSession, cloud_settings: Settings
) -> None:
    assert await _try(session, cloud_settings, "a\nb@example.test", "wrong") == "other"
    assert await session.get(EntraPasswordAttempt, "a\nb@example.test") is None


async def test_old_counts_are_removed_by_the_expiry_pass(
    session: AsyncSession, cloud_settings: Settings
) -> None:
    await _try(session, cloud_settings, "ghost@example.test", "wrong")
    await azure_signin.expire(session, NOW + timedelta(days=2))
    assert await session.get(EntraPasswordAttempt, "ghost@example.test") is None
