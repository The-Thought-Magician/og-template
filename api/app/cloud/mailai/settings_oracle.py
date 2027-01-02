"""Settings of the Oracle mail and AI calls of our cloud. Each switch is off by default.

Mail goes through the app's own mail sender (EMAIL_PROVIDER). AI text goes through the app's own
AI provider (AI_TEXT_PROVIDER) and its daily limits, counted for the app user that the key belongs
to. With a switch off, its calls are refused with a plain sentence. The server reads this class as
`OracleMailaiSettings()`, next to the other settings.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class OracleMailaiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Sending email through the app's mail sender. Off until true.
    cloud_mailai_oracle_send_enabled: bool = False
    # The most emails one key may send in any 24 hours.
    cloud_mailai_oracle_send_a_day: int = Field(default=100, ge=0)
    # AI text through the app's AI provider. Off until true.
    cloud_mailai_oracle_ai_enabled: bool = False
    # The most output tokens one chat call may ask for. The app's own limit for one answer is 4096.
    cloud_mailai_oracle_max_output_tokens: int = Field(default=4096, ge=1, le=4096)
