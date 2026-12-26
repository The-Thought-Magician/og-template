"""Z.ai, through its chat completions API."""

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings
from app.platforms.ai_text import Writer
from app.platforms.openai_chat import OpenAiChat

PLATFORM = Platform(
    name="Z.ai",
    kind="backend",
    docs="https://docs.z.ai/api-reference/llm/chat-completion",
    tested="fake",
)


class Settings(PlatformSettings):
    zai_api_key: SecretStr
    zai_model: str


def connect(http: httpx.AsyncClient) -> Writer:
    settings = Settings.read()
    return OpenAiChat(
        http,
        PLATFORM.name,
        "https://api.z.ai/api/paas/v4/chat/completions",
        settings.zai_api_key.get_secret_value(),
        settings.zai_model,
        limit_field="max_tokens",
    )
