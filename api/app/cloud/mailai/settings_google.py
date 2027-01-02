"""Settings of the Google AI text calls of our cloud (Vertex AI Gemini). Off and safe by default.

The app's own AI provider answers, so its setting (AI_TEXT_PROVIDER) must be set too.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GoogleAiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Off: every Vertex AI call is refused until the owner turns it on.
    cloud_mailai_google_enabled: bool = False
    # The most output tokens one call may ask for. The app's own limit for one answer is 4096.
    cloud_mailai_google_max_output_tokens: int = Field(default=4096, ge=1, le=4096)
