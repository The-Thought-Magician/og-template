from typing import ClassVar

import pytest

from app.assistant.voice import words
from app.platforms import PlatformError
from app.platforms.transcribe import Audio, Unusable

NOTE = Audio(b"sound", "audio/ogg")


class Ears:
    """A fake transcriber."""

    max_seconds: ClassVar[int] = 300

    def __init__(self, hears: str | Exception = "Call the bank.") -> None:
        self.hears = hears
        self.notes: list[Audio] = []

    async def transcribe(self, audio: Audio) -> str:
        self.notes.append(audio)
        if isinstance(self.hears, Exception):
            raise self.hears
        return self.hears


async def test_the_words_are_cleaned_and_kept_as_short_as_a_typed_message() -> None:
    assert await words(Ears("  Call\x00 the bank.  "), NOTE) == "Call the bank."
    assert len(await words(Ears("a" * 20_000), NOTE)) == 10_000


@pytest.mark.parametrize(
    ("hears", "sentence"),
    [
        ("", "I heard no words in that voice note."),
        (" \n", "I heard no words in that voice note."),
        (Unusable("I could not read that voice note."), "I could not read that voice note."),
        (PlatformError("OpenAI", 500), "I could not turn that voice note into text. Try again."),
        (OSError("private path"), "I could not turn that voice note into text. Try again."),
    ],
)
async def test_every_failure_is_one_plain_sentence(
    hears: str | Exception, sentence: str, caplog: pytest.LogCaptureFixture
) -> None:
    with pytest.raises(Unusable) as caught:
        await words(Ears(hears), NOTE)
    assert str(caught.value) == sentence
    assert "private path" not in caplog.text
