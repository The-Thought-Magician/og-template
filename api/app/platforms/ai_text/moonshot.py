"""Moonshot AI (Kimi), through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Moonshot AI",
    kind="backend",
    docs="https://platform.kimi.ai/docs/api/chat",
    tested="fake",
)


class Settings(PlatformSettings):
    moonshot_api_key: SecretStr
    moonshot_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.moonshot.ai/v1/chat/completions",
        settings.moonshot_api_key.get_secret_value(),
        settings.moonshot_model,
        limit_field="max_completion_tokens",
        stream_usage=True,
    )
