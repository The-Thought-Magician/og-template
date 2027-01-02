"""Settings of the Stalwart mail server, used through app/mailserver/stalwart.py.

Off unless STALWART_ENABLED=true. Stalwart runs in its own container (deploy/stalwart), and its
management calls go to STALWART_URL, which is on this machine by default.
"""

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.platforms import secure_address


class StalwartSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_prefix="STALWART_", extra="ignore", env_ignore_empty=True
    )

    # Turns the Stalwart connection on. Off until true; while off, its calls are refused.
    enabled: bool = False
    # Stalwart's HTTP listener. Plain http is allowed only for localhost and 127.0.0.1.
    url: str = "http://127.0.0.1:8080"
    # An API key made in Stalwart's admin page (it starts with API_). It is sent only as a Bearer
    # token.
    api_key: SecretStr | None = None
    # Seconds one call to Stalwart may take, above 0 and at most 120.
    timeout_seconds: float = Field(default=10.0, gt=0, le=120)

    @field_validator("url")
    @classmethod
    def _address(cls, value: str) -> str:
        return secure_address(value)
