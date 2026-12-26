"""DeepSeek, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="DeepSeek",
    kind="backend",
    docs="https://api-docs.deepseek.com/api/create-chat-completion",
    tested="fake",
)


class Settings(PlatformSettings):
    deepseek_api_key: SecretStr
    deepseek_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.deepseek.com/chat/completions",
        settings.deepseek_api_key.get_secret_value(),
        settings.deepseek_model,
        limit_field="max_tokens",
        stream_usage=True,
    )
