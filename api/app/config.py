from typing import Annotated

from fastapi import Depends, Request
from pydantic import Field, PositiveInt
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str
    app_name: str = "OG Template"
    web_origin: str = "http://localhost:3000"
    session_days: int = 30
    free_daily_limit: int = 5
    pro_daily_limit: int = 100

    # Where new checkouts go. Each platform's own settings are in app/platforms/payments/.
    payments_provider: str | None = None
    pro_price: str | None = None
    # The one-time product. The amount is in the smallest unit of the currency.
    pay_product: str | None = None
    pay_amount: PositiveInt | None = None
    pay_currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")

    insights_enabled: bool = True
    anthropic_api_key: str | None = None
    ai_model: str = "claude-haiku-5-5"

    email_provider: str | None = None
    email_from: str = "noreply@localhost"

    sms_provider: str | None = None

    # Files are off until this names a platform in app/platforms/storage/.
    storage_provider: str | None = None
    file_max_bytes: PositiveInt = 100 * 1024 * 1024
    user_max_bytes: PositiveInt = 1024 * 1024 * 1024
    user_max_files: PositiveInt = 200

    inbox_provider: str | None = None
    mail_addresses: str = ""
    mail_forward_to: str | None = None


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


AppSettings = Annotated[Settings, Depends(get_settings)]
