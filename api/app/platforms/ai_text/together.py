"""Together AI, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Together AI",
    kind="backend",
    docs="https://docs.together.ai/reference/chat-completions",
    tested="fake",
)


class Settings(PlatformSettings):
    together_api_key: SecretStr
    together_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.together.ai/v1/chat/completions",
        settings.together_api_key.get_secret_value(),
        settings.together_model,
        limit_field="max_tokens",
    )
