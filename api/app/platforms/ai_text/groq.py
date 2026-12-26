"""Groq, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Groq",
    kind="backend",
    docs="https://console.groq.com/docs/api-reference",
    tested="fake",
)


class Settings(PlatformSettings):
    groq_api_key: SecretStr
    groq_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.groq.com/openai/v1/chat/completions",
        settings.groq_api_key.get_secret_value(),
        settings.groq_model,
        limit_field="max_completion_tokens",
    )
