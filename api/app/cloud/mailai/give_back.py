"""Gives one counted AI request back when a stream fails after it has started.

The request is taken before the stream begins, in a transaction that has ended by the time the
stream runs, so the give-back opens its own transaction through the server's session maker.
"""

from collections.abc import Awaitable, Callable

from app import ai
from app.cloud.call import Call
from app.platforms import PlatformError
from app.platforms.ai_text import Prompt, Reply

Give = Callable[[], Awaitable[None]]


def giver(call: Call, taken: ai.Ai) -> Give:
    """The give-back of one request. It does nothing when the call has no session maker."""

    async def give() -> None:
        if call.sessions is None:
            return
        async with call.sessions.begin() as session:
            await ai._give_back(session, taken.team_id, taken.user_id, taken.day)

    return give


async def taken_answer(call: Call, taken: ai.Ai, prompt: Prompt) -> Reply:
    """One answer of a request that is already taken. When the provider does not answer, the
    request is given back in a transaction of its own: taking a request ends the call's
    transaction, so the taken request cannot give itself back in that one. The provider's error
    goes on to the caller."""
    try:
        return await taken.writer.answer(prompt)
    except PlatformError:
        await giver(call, taken)()
        raise
