"""The Vertex AI text calls, answered by the app's own AI provider and counted in its daily limits.

A request is taken from the limits of the app user that the key belongs to before the provider is
called, and it is given back when the provider does not answer. The model's name is never made up:
`modelVersion` is the model the app's provider is set to, not the name the client asked for.
"""

from collections.abc import AsyncIterator
from datetime import datetime

from fastapi import HTTPException

from app import ai
from app.cloud.auth import Caller
from app.cloud.call import Call, Refused
from app.cloud.mailai import give_back
from app.cloud.mailai import google_values as values
from app.cloud.mailai.give_back import Give, giver
from app.cloud.mailai.model_name import model_of  # noqa: F401 (google.py reads the name here)
from app.models import User
from app.platforms import PlatformError
from app.platforms.ai_text import Prompt, Reply, Writer

NOT_SET = "AI text is not set up on this server. Set AI_TEXT_PROVIDER."
NO_USER = "This key has no app user whose AI limit pays for its requests. Set one with --ai-user."
UNAVAILABLE = "The AI service did not answer. Try again."
GONE = "The app user of this key is gone."


def _refused(error: HTTPException) -> Refused:
    """The app's own refusals, in Google's shape. The app's sentences are plain and safe to show."""
    message = str(error.detail)
    if error.status_code == 404:
        return Refused("FAILED_PRECONDITION", NOT_SET, 400)
    if error.status_code == 403:
        return Refused("PERMISSION_DENIED", message, 403)
    if error.status_code == 429:
        return Refused("RESOURCE_EXHAUSTED", message, 429)
    return Refused("UNAVAILABLE", UNAVAILABLE, 503)


async def _user(call: Call, caller: Caller) -> User:
    if caller.ai_user_id is None:
        raise Refused("PERMISSION_DENIED", NO_USER, 403)
    user = await call.session.get(User, caller.ai_user_id)
    if user is None:
        raise Refused("PERMISSION_DENIED", GONE, 403)
    return user


async def _take(call: Call, caller: Caller, writer: Writer) -> ai.Ai:
    """One request from the day's limits of the key's app user. Personal and team limits are the
    app's; this cloud calls have no team."""
    user = await _user(call, caller)
    try:
        return await ai.take(call.session, call.settings, writer, user, None)
    except HTTPException as error:
        raise _refused(error) from None


async def answer_text(call: Call, caller: Caller, writer: Writer, prompt: Prompt) -> Reply:
    """One answer, or a refusal. The request is given back when the provider does not answer."""
    taken = await _take(call, caller, writer)
    try:
        return await give_back.taken_answer(call, taken, prompt)
    except PlatformError:
        raise Refused("UNAVAILABLE", UNAVAILABLE, 503) from None


async def open_stream(
    call: Call, caller: Caller, writer: Writer, prompt: Prompt
) -> tuple[AsyncIterator[str | Reply], str | Reply, Give]:
    """Starts the answer in pieces. The first piece is read before the answer starts, so that a
    provider that fails at once is refused with a status, and the request is given back. The
    returned `give` gives the request back when the stream fails later."""
    taken = await _take(call, caller, writer)
    give = giver(call, taken)
    items = aiter(writer.stream(prompt))
    try:
        first = await anext(items)
    except (PlatformError, StopAsyncIteration):
        await give()
        raise Refused("UNAVAILABLE", UNAVAILABLE, 503) from None
    return items, first, give


async def frames(
    items: AsyncIterator[str | Reply],
    first: str | Reply,
    model: str,
    response_id: str,
    when: datetime,
    give: Give | None = None,
) -> AsyncIterator[bytes]:
    """The server-sent events: one per piece of text, then the last one with the stop reason and
    the token counts. A failure after the first piece ends the stream with an error object, because
    the status was already sent, and the request is given back through `give`."""
    item: str | Reply = first
    try:
        while True:
            if isinstance(item, Reply):
                last = values.frame("", item.stop, item.tokens, model, response_id, when)
                yield values.event(last)
                return
            piece = values.frame(item, None, None, model, response_id, when)
            yield values.event(piece)
            item = await anext(items)
    except (PlatformError, StopAsyncIteration):
        if give is not None:
            await give()
        yield values.error_event(503, "UNAVAILABLE", UNAVAILABLE)
