import ipaddress
from decimal import Decimal
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, Request
from pydantic import AfterValidator, Field, PositiveInt, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _zone(name: str) -> str:
    ZoneInfo(name)
    return name


def _browser(url: str) -> str:
    """Empty is off. Otherwise the address must be a loopback IP with a port, so that the
    assistant's Chrome is always one on this computer."""
    if not url:
        return url
    parts = urlsplit(url)
    try:
        loopback = ipaddress.ip_address(parts.hostname or "").is_loopback
        port = parts.port
    except ValueError:
        loopback, port = False, None
    if parts.scheme != "http" or not loopback or port is None:
        raise ValueError("ASSISTANT_BROWSER_URL must be http on a loopback IP with a port.")
    return url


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
    boards_enabled: bool = False
    tables_enabled: bool = False
    # Form apps, see docs/contract.md "Form apps": off until true. They need TABLES_ENABLED.
    forms_enabled: bool = False
    # The CRM is a book made with People, Companies and Deals. It needs TABLES_ENABLED.
    crm_enabled: bool = False
    # Meetings are off until this is true. They also need storage, a queue and TRANSCRIBE_PROVIDER.
    meetings_enabled: bool = False
    # The audio of a meeting is deleted this many days after it was recorded.
    meeting_audio_days: int = Field(default=30, ge=1)
    # The limits of a team that has no owner on the pro plan.
    free_team_people: PositiveInt = 10
    free_team_boards: PositiveInt = 10
    free_team_rows: PositiveInt = 10_000
    # Money: ledgers of expenses and income, see docs/contract.md "Money". Off until true.
    money_enabled: bool = False
    free_team_ledgers: PositiveInt = 10
    # Keys the hash of the email that answers a form, so that no address can be read back from it.
    # Required when tables are on: see tables_need_a_form_key.
    form_key: SecretStr = SecretStr("")
    # How many answers one email may send to one form in a day.
    form_answers_a_day: int = Field(default=10, ge=0)
    # Per inviter, so that invites cannot be used to mail strangers in bulk.
    invite_emails_a_day: int = Field(default=20, ge=0)
    anthropic_api_key: str | None = None
    ai_model: str = "claude-haiku-5-5"

    # Text from a model: a platform in app/platforms/ai_text/. See app/ai.py.
    ai_text_provider: str | None = None
    # With claude_cli, the one email that may use it: a personal plan is for its owner only.
    claude_cli_owner_email: str | None = None
    # AI requests a day for a team, and for each person outside any team. Pro applies as for teams.
    free_team_ai_requests: int = Field(default=10, ge=0)
    pro_team_ai_requests: int = Field(default=200, ge=0)

    # Each is off until it names a platform in app/platforms/<feature>/. See docs/features.md.
    contacts_provider: str | None = None
    push_provider: str | None = None
    search_provider: str | None = None
    vectors_provider: str | None = None

    email_provider: str | None = None
    email_from: str = "noreply@localhost"

    sms_provider: str | None = None

    # Files are off until this names a platform in app/platforms/storage/.
    storage_provider: str | None = None
    file_max_bytes: PositiveInt = 100 * 1024 * 1024
    user_max_bytes: PositiveInt = 1024 * 1024 * 1024
    user_max_files: PositiveInt = 200

    # Background jobs are off until this names a platform in app/platforms/queue/.
    queue_provider: str | None = None
    # For jobs on a timetable: a platform in app/platforms/schedule/ that feeds that queue.
    schedule_provider: str | None = None
    jobs_timeout_seconds: int = Field(default=240, ge=1, le=3600)

    # Alerts are off until this names a platform in app/platforms/alerts/.
    alerts_provider: str | None = None

    # Log shipping is off until this names a platform in app/platforms/logs/.
    logs_provider: str | None = None
    metrics_provider: str | None = None
    # "database" is our own checker, which the worker runs.
    uptime_provider: str | None = None
    logs_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # Our own queue and schedule server, `python -m app.cloud`, see docs/jobs.md.
    cloud_secret: SecretStr | None = None
    cloud_port: int = 8200
    cloud_account_id: str = Field(default="000000000000", pattern=r"^\d{12}$")
    cloud_region: str = "us-east-1"
    # The secrets calls of the four clouds. TLS is needed by Azure's client, which sends tokens
    # over https only. The public address is what key files, challenges and ids show.
    cloud_tls_cert: str | None = None
    cloud_tls_key: str | None = None
    cloud_public_url: str | None = None

    # Live updates are off until this names a platform in app/platforms/realtime/.
    realtime_provider: str | None = None

    # The browser platforms, each a file in web/platforms/<feature>/. See docs/browser-platforms.md.
    analytics_provider: str | None = None
    browser_errors_provider: str | None = None
    chat_widget_provider: str | None = None
    # Also the server check in app/platforms/captcha/, which sign up then asks for.
    captcha_provider: str | None = None
    video_provider: str | None = None
    maps_provider: str | None = None
    flags_provider: str | None = None
    # The web server reads the posts itself, with its own environment's keys.
    content_provider: str | None = None
    scheduling_provider: str | None = None
    forms_provider: str | None = None
    comments_provider: str | None = None

    inbox_provider: str | None = None
    mail_addresses: str = ""
    mail_forward_to: str | None = None

    # The personal assistant. Off unless both of the first two are set.
    assistant_enabled: bool = False
    assistant_owner_email: str | None = None
    assistant_model: str = "claude-haiku-5-5"
    assistant_daily_limit_usd: Decimal = Field(default=Decimal(1), ge=0)
    # The most any person may set their own daily limit to. Unset, there is no cap.
    assistant_max_limit_usd: Decimal | None = Field(default=None, ge=0)
    # Google for the assistant: its mail and calendar grants. Connecting needs both client values
    # and ASSISTANT_KEY, which seals the refresh tokens in the database.
    assistant_google_client_id: str | None = None
    assistant_google_client_secret: SecretStr | None = None
    assistant_key: SecretStr = SecretStr("")
    assistant_timezone: Annotated[str, AfterValidator(_zone)] = "Asia/Kolkata"
    # The assistant's own Chrome, see docs/assistant.md "The browser". Empty means off.
    assistant_browser_url: Annotated[str, AfterValidator(_browser)] = ""
    telegram_bot_token: SecretStr | None = None
    # Voice notes are heard only when this names a file in app/platforms/transcribe.
    transcribe_provider: str | None = None
    # Talk, see docs/contract.md "Talk": off until true. It needs TRANSCRIBE_PROVIDER to hear.
    talk_enabled: bool = False
    # Recordings a person may make in an hour, in each server process. Talk is refused past it.
    talk_recordings_an_hour: int = Field(default=60, ge=0)
    # Automations, see docs/contract.md "Automations": off until true. Web addresses in them
    # need FORM_KEY, which seals their signing secrets.
    automations_enabled: bool = False
    # Email steps send real mail only when this is true; otherwise a run says "Email is off here."
    automation_email: bool = False
    automation_runs_a_day: int = Field(default=1000, ge=0)
    free_team_automation_emails: int = Field(default=20, ge=0)
    pro_team_automation_emails: int = Field(default=50, ge=0)

    @model_validator(mode="after")
    def tables_need_a_form_key(self) -> Self:
        if self.tables_enabled and not self.form_key.get_secret_value():
            raise ValueError(
                "Set FORM_KEY when TABLES_ENABLED is true: a long random text, made with "
                'python3 -c "import secrets; print(secrets.token_urlsafe(32))".'
            )
        return self

    @model_validator(mode="after")
    def forms_need_tables(self) -> Self:
        if self.forms_enabled and not self.tables_enabled:
            raise ValueError(
                "Set TABLES_ENABLED when FORMS_ENABLED is true: a form app is a table."
            )
        return self

    @model_validator(mode="after")
    def cloud_tls_both_or_neither(self) -> Self:
        if bool(self.cloud_tls_cert) != bool(self.cloud_tls_key):
            raise ValueError("Set CLOUD_TLS_CERT and CLOUD_TLS_KEY together, or neither.")
        return self

    @model_validator(mode="after")
    def crm_needs_tables(self) -> Self:
        if self.crm_enabled and not self.tables_enabled:
            raise ValueError("Set TABLES_ENABLED=true when CRM_ENABLED is true: a CRM is a book.")
        return self

    @model_validator(mode="after")
    def automations_need_a_form_key(self) -> Self:
        if self.automations_enabled and not self.form_key.get_secret_value():
            raise ValueError(
                "Set FORM_KEY when AUTOMATIONS_ENABLED is true: it seals the signing secrets "
                "of web address steps. Use the same text as for TABLES_ENABLED."
            )
        return self

    @model_validator(mode="after")
    def automations_need_a_queue_and_a_schedule(self) -> Self:
        # Without a queue every run would wait for ever, and without a schedule no timed one starts.
        if self.automations_enabled and not (self.queue_provider and self.schedule_provider):
            raise ValueError(
                "Set QUEUE_PROVIDER and SCHEDULE_PROVIDER when AUTOMATIONS_ENABLED is true, "
                "and run the worker: it does the steps. See docs/jobs.md."
            )
        return self

    @model_validator(mode="after")
    def claude_cli_needs_its_owner(self) -> Self:
        if (
            self.ai_text_provider == "claude_cli"
            and not (self.claude_cli_owner_email or "").strip()
        ):
            raise ValueError(
                "Set CLAUDE_CLI_OWNER_EMAIL when AI_TEXT_PROVIDER is claude_cli: "
                "it is the one email that may use it."
            )
        return self

    @property
    def teams(self) -> bool:
        """On when any feature that uses teams is on."""
        return (
            self.boards_enabled
            or self.tables_enabled
            or self.meetings_enabled
            or self.money_enabled
        )

    @property
    def browser_platforms(self) -> dict[str, str]:
        chosen = {
            "analytics": self.analytics_provider,
            "browser_errors": self.browser_errors_provider,
            "chat_widget": self.chat_widget_provider,
            "captcha": self.captcha_provider,
            "video": self.video_provider,
            "maps": self.maps_provider,
            "flags": self.flags_provider,
            "content": self.content_provider,
            "scheduling": self.scheduling_provider,
            "forms": self.forms_provider,
            "comments": self.comments_provider,
        }
        return {feature: name for feature, name in chosen.items() if name}

    @property
    def assistant_owner(self) -> str | None:
        """The owner's email when the assistant is on."""
        if self.assistant_enabled and self.assistant_owner_email:
            return self.assistant_owner_email.strip().lower()
        return None


def get_settings(request: Request) -> Settings:
    return request.app.state.settings


AppSettings = Annotated[Settings, Depends(get_settings)]
