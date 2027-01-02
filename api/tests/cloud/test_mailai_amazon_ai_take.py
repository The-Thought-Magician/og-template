"""Amazon's AI take, without a database: the app user of a key, the app's refusals in Amazon's
shape, and a key's own daily limit when it is zero. A give-back of a call without a session maker
does nothing."""

from collections.abc import Awaitable
from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

import pytest
from fastapi import HTTPException

from app import ai as app_ai
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused, Request
from app.cloud.mailai import amazon_ai

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)


class FakeSession:
    """Only the one read of the take: the key's app user, or none when it is gone."""

    def __init__(self, user: object | None) -> None:
        self.user = user

    async def get(self, _model: object, _key: object) -> object | None:
        return self.user


def call_with(user: object | None, limit: int = 2) -> Call:
    request = Request("POST", "/model/anthropic.claude-x/converse", "", {}, b"", "req-1")
    settings = SimpleNamespace(mailai=SimpleNamespace(cloud_ai_a_day=limit))
    return Call(request, FakeSession(user), settings, NOW)  # type: ignore[arg-type]  # fakes


def user_key() -> Caller:
    return Caller("key", None, None, cloud="amazon", ai_prefix="anthropic.", ai_user_id=uuid4())


def own_key() -> Caller:
    return Caller("key", None, None, cloud="amazon", ai_prefix="anthropic.")


async def refusal_of(work: Awaitable[object]) -> Refused:
    with pytest.raises(Refused) as caught:
        await work
    return caught.value


async def test_a_key_whose_app_user_is_gone_is_refused() -> None:
    work = amazon_ai.take(call_with(None), user_key(), None)  # type: ignore[arg-type]  # fake
    refusal = await refusal_of(work)
    assert (refusal.code, refusal.status) == ("AccessDeniedException", 403)
    assert refusal.message == amazon_ai.GONE


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (403, ("AccessDeniedException", 403)),
        (429, ("ServiceQuotaExceededException", 400)),
        (500, ("ServiceUnavailableException", 503)),
    ],
)
async def test_the_apps_own_refusals_keep_their_meaning_in_amazons_shape(
    monkeypatch: pytest.MonkeyPatch, status: int, expected: tuple[str, int]
) -> None:
    async def take(*_args: object) -> None:
        raise HTTPException(status, "The app says no.")

    monkeypatch.setattr(app_ai, "take", take)
    user = SimpleNamespace(id=uuid4())
    work = amazon_ai.take(call_with(user), user_key(), None)  # type: ignore[arg-type]  # fake
    refusal = await refusal_of(work)
    assert (refusal.code, refusal.status) == expected
    if status != 500:
        assert refusal.message == "The app says no."


async def test_a_key_with_no_daily_limit_is_refused_before_any_count() -> None:
    work = amazon_ai.take(call_with(None, limit=0), own_key(), None)  # type: ignore[arg-type]
    refusal = await refusal_of(work)
    assert (refusal.code, refusal.status) == ("ServiceQuotaExceededException", 400)
    assert refusal.message == amazon_ai.NO_LIMIT


async def test_a_give_back_of_a_call_with_no_session_maker_does_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def never(*_args: object) -> None:
        raise AssertionError("no give-back is written without a session maker")

    monkeypatch.setattr(amazon_ai, "give_back", never)
    give = amazon_ai._own_giver(call_with(None), "key-1", NOW.date())  # type: ignore[arg-type]
    await give()
