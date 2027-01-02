"""Settings of the Azure mail and AI calls of our cloud. Each switch is off and safe by default.

Mail goes through the app's own mail sender (EMAIL_PROVIDER). AI text goes through the app's own
AI provider (AI_TEXT_PROVIDER), and its daily limits count each request. With a switch off, its
calls are refused with a plain sentence. Read by the server next to the other settings.
"""

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class AzureMailaiSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # Sending email through Communication Services Email. Off until true.
    cloud_mailai_azure_mail_enabled: bool = False
    # The most emails one key may send in any 24 hours. Azure does not report a quota here.
    cloud_mailai_azure_mail_a_day: int = Field(default=100, ge=0)
    # Azure OpenAI calls through the app's AI provider. Off until true.
    cloud_mailai_azure_ai_enabled: bool = False
    # The most output tokens one call may ask for. The app's own limit for one answer is 4096.
    cloud_mailai_azure_max_output_tokens: int = Field(default=4096, ge=1, le=4096)
