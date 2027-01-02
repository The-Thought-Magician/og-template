"""The daily upkeep loop: it runs again after each day, and it runs at once when the stop event is
set during the wait."""

import asyncio

import pytest

from app.mailserver import housekeeping
from app.mailserver.settings_imap import ImapSettings
from app.mailserver.settings_mail import MailserverSettings
from tests.mailserver.fakes import fake_sessions


async def test_upkeep_runs_again_after_each_day_until_stopped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stop = asyncio.Event()
    runs: list[int] = []

    async def once(*args: object) -> None:
        runs.append(len(runs) + 1)
        if len(runs) == 2:
            stop.set()

    monkeypatch.setattr(housekeeping, "run_once", once)
    monkeypatch.setattr(housekeeping, "DAY_SECONDS", 0.01)
    await housekeeping.run(fake_sessions([]), MailserverSettings(), ImapSettings(), stop)
    assert runs == [1, 2]
