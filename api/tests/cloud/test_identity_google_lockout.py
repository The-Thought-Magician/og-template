"""Identity Platform's count of wrong tries: a right try ends the count, the try that reaches the
limit locks the address, and two tries that race for the first row are both counted."""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.identity import google_lockout
from app.cloud.identity.settings_google import IdentityGoogleSettings
from app.cloud.identity.tables_google import CloudIdentityAttempt

PROJECT = "p1"
EMAIL = "count@example.test"


async def test_a_right_try_ends_the_count_and_the_limit_locks(cloud: FastAPI) -> None:
    settings = IdentityGoogleSettings(identity_google_lock_tries=3)
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        assert await google_lockout.wrong(session, PROJECT, EMAIL, now, settings) is False
        await google_lockout.clear(session, PROJECT, EMAIL)
    async with cloud.state.sessions.begin() as session:
        assert await google_lockout.wrong(session, PROJECT, EMAIL, now, settings) is False
        assert await google_lockout.wrong(session, PROJECT, EMAIL, now, settings) is False
        assert await google_lockout.wrong(session, PROJECT, EMAIL, now, settings) is True


async def test_two_first_tries_at_once_are_both_counted(
    cloud: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = IdentityGoogleSettings(identity_google_lock_tries=2)
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        assert (
            await google_lockout.wrong(session, PROJECT, "race@example.test", now, settings)
            is False
        )
    original = google_lockout._row
    missed = []

    async def missed_once(
        session: AsyncSession, project: str, email: str
    ) -> CloudIdentityAttempt | None:
        if not missed:
            missed.append(True)
            return None
        return await original(session, project, email)

    monkeypatch.setattr(google_lockout, "_row", missed_once)
    async with cloud.state.sessions.begin() as session:
        assert (
            await google_lockout.wrong(session, PROJECT, "race@example.test", now, settings) is True
        )


async def test_the_count_starts_again_after_its_window(cloud: FastAPI) -> None:
    settings = IdentityGoogleSettings(identity_google_lock_tries=2)
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        assert (
            await google_lockout.wrong(session, PROJECT, "window@example.test", now, settings)
            is False
        )
    later = now + timedelta(days=1)
    async with cloud.state.sessions.begin() as session:
        assert (
            await google_lockout.wrong(session, PROJECT, "window@example.test", later, settings)
            is False
        )
