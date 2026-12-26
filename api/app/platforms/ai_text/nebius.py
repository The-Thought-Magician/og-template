"""Nebius Token Factory, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Nebius Token Factory",
    kind="backend",
    docs="https://docs.tokenfactory.nebius.com/api-reference/inference/create-chat-completion",
    tested="fake",
)


class Settings(PlatformSettings):
    nebius_api_key: SecretStr
    nebius_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.tokenfactory.nebius.com/v1/chat/completions",
        settings.nebius_api_key.get_secret_value(),
        settings.nebius_model,
        limit_field="max_tokens",
    )
