from typing import Annotated

from fastapi import Depends, Request
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str
    app_name: str = "OG Template"
    web_origin: str = "http://localhost:3000"
    session_days: int = 30
    free_daily_limit: int = 5
    pro_daily_limit: int = 100

    razorpay_key_id: str | None = None
    razorpay_key_secret: str | None = None
    razorpay_webhook_secret: str | None = None
    razorpay_plan_id: str | None = None
    pro_price: str | None = None

    insights_enabled: bool = True
    anthropic_api_key: str | None = None
    ai_model: str = "claude-haiku-5-5"

    email_provider: str | None = None
    email_from: str = "noreply@localhost"

    sms_provider: str | None = None

    inbox_provider: str | None = None
    mail_addresses: str = ""
    mail_forward_to: str | None = None

    @property
    def payments_ready(self) -> bool:
        return bool(
            self.razorpay_key_id
            and self.razorpay_key_secret
            and self.razorpay_webhook_secret
            and self.razorpay_plan_id
        )


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


AppSettings = Annotated[Settings, Depends(get_settings)]
