from typing import Annotated

from fastapi import Depends, Request
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    app_name: str = "OG Template"
    web_origin: str = "http://localhost:3000"
    session_days: int = 30
    free_daily_limit: int = 5
    pro_daily_limit: int = 100

    stripe_secret_key: str | None = None
    stripe_webhook_secret: str | None = None
    stripe_price_id: str | None = None

    insights_enabled: bool = True
    anthropic_api_key: str | None = None
    ai_model: str = "claude-haiku-5-5"

    @property
    def payments_ready(self) -> bool:
        return bool(self.stripe_secret_key and self.stripe_webhook_secret and self.stripe_price_id)


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


AppSettings = Annotated[Settings, Depends(get_settings)]
