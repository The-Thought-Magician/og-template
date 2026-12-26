"""A voice note becomes text, which is then treated exactly as a typed message."""

import logging

from app.assistant.text import clean
from app.platforms import PlatformError
from app.platforms.transcribe import Audio, Transcriber, Unusable

log = logging.getLogger("app.assistant")
# As long as a typed message may be.
LIMIT = 10_000
OFF = "Voice notes are not turned on. Type your message."
NO_WORDS = "I heard no words in that voice note."
TOO_BIG = "That voice note is too big. Send a shorter one."
NOT_FETCHED = "I could not get that voice note from Telegram. Send it again."
FAILED = "I could not turn that voice note into text. Try again."


async def words(transcriber: Transcriber, audio: Audio) -> str:
    """Raises Unusable with one plain sentence for the owner."""
    try:
        text = await transcriber.transcribe(audio)
    except Unusable:
        raise
    except Exception as error:
        code = f" {error.http_status} {error.code}" if isinstance(error, PlatformError) else ""
        log.warning("voice note not transcribed: %s%s", type(error).__name__, code)
        raise Unusable(FAILED) from None
    text = clean(text).strip()[:LIMIT]
    if not text:
        raise Unusable(NO_WORDS)
    return text
