"""Cerebras, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Cerebras",
    kind="backend",
    docs="https://inference-docs.cerebras.ai/api-reference/chat-completions",
    tested="fake",
)


class Settings(PlatformSettings):
    cerebras_api_key: SecretStr
    cerebras_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.cerebras.ai/v1/chat/completions",
        settings.cerebras_api_key.get_secret_value(),
        settings.cerebras_model,
        limit_field="max_completion_tokens",
    )
