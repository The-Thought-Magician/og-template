"""What a meeting needs before it can be recorded: storage, a queue and speech to text."""

from app.config import Settings

NEEDED = (
    ("storage_provider", "STORAGE_PROVIDER"),
    ("queue_provider", "QUEUE_PROVIDER"),
    ("transcribe_provider", "TRANSCRIBE_PROVIDER"),
)


def missing(settings: Settings) -> list[str]:
    return [name for field, name in NEEDED if not getattr(settings, field)]


def sentence(names: list[str]) -> str:
    return f"Meetings need these settings first: {', '.join(names)}."
