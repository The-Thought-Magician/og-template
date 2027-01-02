"""AI text through the app's own AI provider, counted per UTC day.

A key with an app user (`--ai-user EMAIL`) is counted in that user's daily limits, as the other
clouds count theirs. A key without one has its own count, with the limit `cloud_ai_a_day`, because
a key is neither a person nor a team. Each taken request is committed when it is taken, and it is
given back when the provider does not answer, in a transaction of its own.
"""

from datetime import date

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import ai
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.mailai import amazon_common
from app.cloud.mailai.give_back import Give, giver
from app.cloud.mailai.model_name import NO_MODEL, model_of
from app.cloud.mailai.tables_amazon import CloudAiUse
from app.models import User
from app.platforms.ai_text import Writer

OFF = "AI calls are switched off on this server."
NO_LIMIT = "AI requests are allowed 0 a day on this server, so none is answered."
USED_UP = "The limit of {} AI requests a day is used up. Try again tomorrow."
GONE = "The app user of this key is gone."
UNAVAILABLE = "The AI service did not answer. Try again."


def writer_of(call: Call) -> Writer:
    """The app's AI provider, when AI calls are on and the provider is set."""
    if not call.settings.mailai.cloud_ai or call.writer is None:
        raise Refused("AccessDeniedException", OFF, 403)
    return call.writer


def served_model(call: Call) -> str:
    """The model that answers: the app's provider setting, read as the other parts read it."""
    model = model_of(call.settings.ai_text_provider or "")
    if not model:  # No provider set: no model is named.
        raise Refused("InternalServerException", NO_MODEL, 500)
    return model


async def take(call: Call, caller: Caller, writer: Writer) -> Give:
    """Takes one of the key's requests before the provider is called. Refused when the limit is
    used up. Returns the give-back, for a stream that fails after it has started."""
    if caller.ai_user_id is None:
        day = await _take_own(call, caller)
        return _own_giver(call, caller.key_id, day)
    return giver(call, await _take_user(call, caller, writer))


async def _take_user(call: Call, caller: Caller, writer: Writer) -> ai.Ai:
    """One request from the day's limits of the key's app user. Personal and team limits are the
    app's; these cloud calls have no team."""
    user = await call.session.get(User, caller.ai_user_id)
    if user is None:
        raise Refused("AccessDeniedException", GONE, 403)
    try:
        return await ai.take(call.session, call.settings, writer, user, None)
    except HTTPException as error:
        raise _refused(error) from None


def _refused(error: HTTPException) -> Refused:
    """The app's refusals in Amazon's shape. The app's own sentences are plain and safe to show."""
    message = str(error.detail)
    if error.status_code == 403:
        return Refused("AccessDeniedException", message, 403)
    if error.status_code == 429:
        return Refused("ServiceQuotaExceededException", message, 400)
    return Refused("ServiceUnavailableException", UNAVAILABLE, 503)


async def _take_own(call: Call, caller: Caller) -> date:
    """Takes one of the key's own requests for today. Refused when its limit is used up."""
    limit = call.settings.mailai.cloud_ai_a_day
    if limit <= 0:
        raise Refused("ServiceQuotaExceededException", NO_LIMIT, 400)
    day = call.now.date()
    await amazon_common.lock(call.session, caller.key_id)
    used = await call.session.scalar(
        select(CloudAiUse.used).where(CloudAiUse.key_id == caller.key_id, CloudAiUse.day == day)
    )
    if (used or 0) >= limit:
        raise Refused("ServiceQuotaExceededException", USED_UP.format(limit), 400)
    await call.session.execute(
        insert(CloudAiUse)
        .values(key_id=caller.key_id, day=day, used=1)
        .on_conflict_do_update(
            index_elements=[CloudAiUse.key_id, CloudAiUse.day],
            set_={"used": CloudAiUse.used + 1},
        )
    )
    await call.session.commit()
    return day


def _own_giver(call: Call, key_id: str, day: date) -> Give:
    """The give-back of one of the key's own requests. It does nothing without a session maker."""

    async def give() -> None:
        if call.sessions is not None:
            await give_back(call.sessions, key_id, day)

    return give


async def give_back(sessions: async_sessionmaker[AsyncSession], key_id: str, day: date) -> None:
    """Returns one request of a stream that failed after it had started. Its own transaction."""
    async with sessions.begin() as session:
        await session.execute(
            update(CloudAiUse)
            .where(CloudAiUse.key_id == key_id, CloudAiUse.day == day, CloudAiUse.used > 0)
            .values(used=CloudAiUse.used - 1)
        )
