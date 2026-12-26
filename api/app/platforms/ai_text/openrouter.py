"""OpenRouter, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="OpenRouter",
    kind="backend",
    docs="https://openrouter.ai/docs/api/api-reference/chat/create-a-chat-completion",
    tested="fake",
)


class Settings(PlatformSettings):
    openrouter_api_key: SecretStr
    openrouter_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://openrouter.ai/api/v1/chat/completions",
        settings.openrouter_api_key.get_secret_value(),
        settings.openrouter_model,
        limit_field="max_completion_tokens",
    )
