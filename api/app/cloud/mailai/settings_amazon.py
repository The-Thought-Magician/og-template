"""Settings of the Amazon mail and AI calls. Each switch is off by default.

Mail goes through the app's own mail sender (EMAIL_PROVIDER). AI text goes through the app's own
AI provider (AI_TEXT_PROVIDER). With a switch off, its calls are refused with a plain sentence.
The server reads this as `settings.mailai`, next to the app's other settings.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class MailaiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Sending email through the app's mail sender. Off until true.
    cloud_mail_send: bool = False
    # The most emails one key may send in any 24 hours. SES reports this as its quota.
    cloud_mail_a_day: int = Field(default=100, ge=0)
    # AI text through the app's AI provider. Off until true.
    cloud_ai: bool = False
    # The most AI requests one key may make in one UTC day, for a key with no app user (--ai-user).
    cloud_ai_a_day: int = Field(default=100, ge=0)
