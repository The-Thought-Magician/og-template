"""OpenAI, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="OpenAI",
    kind="backend",
    docs="https://developers.openai.com/api/reference/resources/chat/subresources/completions/methods/create",
    tested="fake",
)


class Settings(PlatformSettings):
    openai_api_key: SecretStr
    openai_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.openai.com/v1/chat/completions",
        settings.openai_api_key.get_secret_value(),
        settings.openai_model,
        limit_field="max_completion_tokens",
        stream_usage=True,
    )
