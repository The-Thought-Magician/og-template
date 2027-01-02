"""A feed whose readers take one batch at a time takes the feed's lock first, and others do not."""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

from app.cloud.topics.feeds import Taking, take

NOW = datetime(2027, 1, 1, tzinfo=UTC)


def _session() -> AsyncMock:
    result = MagicMock()
    result.scalars.return_value = []
    session = AsyncMock()
    session.execute.return_value = result
    return session


def _statements(session: AsyncMock) -> list[str]:
    return [str(call.args[0]) for call in session.execute.await_args_list]


def test_a_one_batch_take_locks_the_feed_before_it_looks_for_messages() -> None:
    session = _session()
    taking = Taking(lease=timedelta(seconds=30), limit=5, channel="c", one_batch=True)
    asyncio.run(take(session, 7, taking, NOW))
    statements = _statements(session)
    assert "pg_advisory_xact_lock" in statements[0]
    assert all("pg_advisory_xact_lock" not in text for text in statements[1:])


def test_an_ordinary_take_takes_no_feed_lock() -> None:
    session = _session()
    asyncio.run(take(session, 7, Taking(lease=timedelta(seconds=30), limit=5), NOW))
    assert all("pg_advisory_xact_lock" not in text for text in _statements(session))
