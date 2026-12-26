"""xAI, through its chat completions API. Its docs serve the API at api.grok.com."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="xAI",
    kind="backend",
    docs="https://docs.grok.com/developers/rest-api-reference/inference/chat-completions",
    tested="fake",
)


class Settings(PlatformSettings):
    xai_api_key: SecretStr
    xai_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.grok.com/v1/chat/completions",
        settings.xai_api_key.get_secret_value(),
        settings.xai_model,
        limit_field="max_completion_tokens",
        stream_usage=True,
    )
