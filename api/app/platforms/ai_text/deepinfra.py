"""DeepInfra, through its OpenAI compatible chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="DeepInfra",
    kind="backend",
    docs="https://docs.deepinfra.com/chat/overview",
    tested="fake",
)


class Settings(PlatformSettings):
    deepinfra_api_key: SecretStr
    deepinfra_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.deepinfra.com/v1/openai/chat/completions",
        settings.deepinfra_api_key.get_secret_value(),
        settings.deepinfra_model,
        limit_field="max_tokens",
    )
