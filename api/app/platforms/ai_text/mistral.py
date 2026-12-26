"""Mistral AI, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Mistral AI",
    kind="backend",
    docs="https://docs.mistral.ai/api/endpoint/chat",
    tested="fake",
)


class Settings(PlatformSettings):
    mistral_api_key: SecretStr
    mistral_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.mistral.ai/v1/chat/completions",
        settings.mistral_api_key.get_secret_value(),
        settings.mistral_model,
        limit_field="max_tokens",
    )
