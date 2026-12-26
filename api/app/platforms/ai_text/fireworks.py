"""Fireworks AI, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Fireworks AI",
    kind="backend",
    docs="https://docs.fireworks.ai/api-reference/post-chatcompletions",
    tested="fake",
)


class Settings(PlatformSettings):
    fireworks_api_key: SecretStr
    fireworks_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.fireworks.ai/inference/v1/chat/completions",
        settings.fireworks_api_key.get_secret_value(),
        settings.fireworks_model,
        limit_field="max_tokens",
        stream_usage=True,
    )
