import ipaddress
from decimal import Decimal
from typing import Annotated, Literal, Self
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi import Depends, Request
from pydantic import AfterValidator, Field, PositiveInt, SecretStr, model_validator
from pydantic_settings import SettingsConfigDict

from app.cloud.identity.settings_oracle import IdentityOracleSettings
from app.cloud.mailai.settings_amazon import MailaiSettings
from app.errors.settings_errors import ErrorsSettings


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


class Settings(ErrorsSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    # The Postgres database the app keeps its data in. Required: the app does not start without it.
    database_url: str
    # The name shown in pages and in emails. Text.
    app_name: str = "OG Template"
    # The public address of the web app, with no final slash. Sign-in links and OAuth
    # callbacks are built from it.
    web_origin: str = "http://localhost:3000"
    # Days a sign-in stays valid before the person must sign in again.
    session_days: int = 30
    # Actions a free user may take in one day. 0 means none.
    free_daily_limit: int = 5
    # Actions a pro user may take in one day. 0 means none.
    pro_daily_limit: int = 100

    # Where new checkouts go. Each platform's own settings are in app/platforms/payments/.
    payments_provider: str | None = None
    # The price text of the pro plan shown to visitors, such as "₹299 a month"; unset shows none.
    pro_price: str | None = None
    # The id of the one-time product at the payment service; unset turns one-time payment off.
    pay_product: str | None = None
    # The one-time price in the currency's smallest unit; unset turns one-time payment off.
    pay_amount: PositiveInt | None = None
    # The three-letter currency code of the one-time price; unset turns one-time payment off.
    pay_currency: str | None = Field(default=None, pattern="^[A-Z]{3}$")

    # Turns Insights on. False hides its pages and refuses its calls.
    insights_enabled: bool = True
    # Turns Boards on. False hides the feature. Off until true.
    boards_enabled: bool = False
    # Turns Tables on. False hides the feature. Off until true.
    tables_enabled: bool = False
    # Form apps, see docs/contract.md "Form apps": off until true. They need TABLES_ENABLED.
    forms_enabled: bool = False
    # The CRM is a book made with People, Companies and Deals. It needs TABLES_ENABLED.
    crm_enabled: bool = False
    # Meetings are off until this is true. They also need storage, a queue and TRANSCRIBE_PROVIDER.
    meetings_enabled: bool = False
    # The audio of a meeting is deleted this many days after it was recorded.
    meeting_audio_days: int = Field(default=30, ge=1)
    # The most people in a team that has no owner on the pro plan, a count.
    free_team_people: PositiveInt = 10
    # The most boards, archived ones and templates not counted, in a team without pro.
    free_team_boards: PositiveInt = 10
    # The most table rows, in all books together, that a team without pro may hold.
    free_team_rows: PositiveInt = 10_000
    # Money: ledgers of expenses and income, see docs/contract.md "Money". Off until true.
    money_enabled: bool = False
    # The most money ledgers, archived ones not counted, in a team without pro.
    free_team_ledgers: PositiveInt = 10
    # Keys the hash of the email that answers a form, so that no address can be read back from it.
    # Required when tables are on: see tables_need_a_form_key.
    form_key: SecretStr = SecretStr("")
    # How many answers one email may send to one form in a day.
    form_answers_a_day: int = Field(default=10, ge=0)
    # The most invite emails one person may send in a day; 0 means none.
    invite_emails_a_day: int = Field(default=20, ge=0)
    # The Anthropic API key; unset means the app makes no Anthropic API client.
    anthropic_api_key: str | None = None
    # The model name that writes and answers questions about Insights reports.
    ai_model: str = "claude-haiku-5-5"

    # Text from a model: a platform in app/platforms/ai_text/. See app/ai.py.
    ai_text_provider: str | None = None
    # With claude_cli, the one email that may use it: a personal plan is for its owner only.
    claude_cli_owner_email: str | None = None
    # AI requests a day for a team, or a person outside any team, without pro; 0 means none.
    free_team_ai_requests: int = Field(default=10, ge=0)
    # AI requests a day for a team, or a person outside any team, with pro; 0 means none.
    pro_team_ai_requests: int = Field(default=200, ge=0)

    # The platform in app/platforms/contacts/ that keeps contacts; unset means off.
    contacts_provider: str | None = None
    # The platform in app/platforms/push/ that sends push notifications; unset means off.
    push_provider: str | None = None
    # The search platform in app/platforms/search/, or "postgres" for our own; unset means off.
    search_provider: str | None = None
    # The vector platform in app/platforms/vectors/, or "postgres" for our own; unset means off.
    vectors_provider: str | None = None

    # The platform in app/platforms/email/ that sends email. Empty means email is off.
    email_provider: str | None = None
    # The sender address on outgoing email. An address.
    email_from: str = "noreply@localhost"

    # The platform in app/platforms/sms/ that sends text messages. Empty means off.
    sms_provider: str | None = None

    # Files are off until this names a platform in app/platforms/storage/.
    storage_provider: str | None = None
    # The largest file a person may upload, in bytes.
    file_max_bytes: PositiveInt = 100 * 1024 * 1024
    # The most bytes of files one person may store, and may upload in a short time.
    user_max_bytes: PositiveInt = 1024 * 1024 * 1024
    # The most files one person may keep, a count.
    user_max_files: PositiveInt = 200

    # Background jobs are off until this names a platform in app/platforms/queue/.
    queue_provider: str | None = None
    # For jobs on a timetable: a platform in app/platforms/schedule/ that feeds that queue.
    schedule_provider: str | None = None
    # The most seconds one background job may run before it is stopped and retried.
    jobs_timeout_seconds: int = Field(default=240, ge=1, le=3600)

    # Alerts are off until this names a platform in app/platforms/alerts/.
    alerts_provider: str | None = None

    # Log shipping is off until this names a platform in app/platforms/logs/.
    logs_provider: str | None = None
    # The platform in app/platforms/metrics/ that receives metrics; unset means off.
    metrics_provider: str | None = None
    # "database" is our own checker, which the worker runs.
    uptime_provider: str | None = None
    # The lowest level of log line sent to LOGS_PROVIDER: DEBUG, INFO, WARNING or ERROR.
    logs_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"

    # The long random value that encrypts our cloud server's access keys; unset, it will not start.
    cloud_secret: SecretStr | None = None
    # The port on 127.0.0.1 that our cloud server (`python -m app.cloud`) listens on.
    cloud_port: int = 8200
    # Our Azure Service Bus, on 127.0.0.1 at this port. 0 is off. TLS comes from CLOUD_TLS_CERT.
    cloud_bus_port: int = Field(default=0, ge=0, le=65535)
    # The 12-digit fake account number that our cloud puts in ARNs and addresses.
    cloud_account_id: str = Field(default="000000000000", pattern=r"^\d{12}$")
    # The region name that our cloud puts in ARNs and checks in signed requests, a text.
    cloud_region: str = "us-east-1"
    # The TLS certificate file of our cloud server (Azure's client needs https); unset means none.
    cloud_tls_cert: str | None = None
    # The key file of CLOUD_TLS_CERT; set both or neither, unset means no TLS.
    cloud_tls_key: str | None = None
    # The URL cloud clients reach us at, used in key files and ids; unset uses 127.0.0.1.
    cloud_public_url: str | None = None
    # Topic pushes to http or private addresses: for development only, so off by default.
    cloud_push_local: bool = False
    # Email pushes of topic subscriptions go through the app's mail sender when this is on.
    cloud_topic_email: bool = False
    # The port on 127.0.0.1 for our cloud's gRPC calls, such as Cloud Monitoring's; 0 is off.
    cloud_grpc_port: int = Field(default=0, ge=0, le=65535)
    # Mail and AI calls of the cloud (app/cloud/mailai), each off until its switch is set.
    mailai: MailaiSettings = Field(default_factory=MailaiSettings)
    # Identity calls of the cloud (app/cloud/identity). Off until `enabled` is set.
    identity_oracle: IdentityOracleSettings = Field(default_factory=IdentityOracleSettings)
    # The identity calls of the four clouds (app/cloud/identity) answer only when this is true.
    identity_enabled: bool = False
    # Turns the Entra identity calls on; false by default.
    identity_azure_enabled: bool = False
    # Seconds an Entra access or ID token stays valid.
    identity_azure_token_seconds: int = Field(default=3600, ge=60, le=86400)

    # Live updates are off until this names a platform in app/platforms/realtime/.
    realtime_provider: str | None = None

    # The analytics file in web/platforms/analytics/ the browser loads; unset means none.
    analytics_provider: str | None = None
    # The browser error file in web/platforms/browser_errors/; unset means none.
    browser_errors_provider: str | None = None
    # The chat widget file in web/platforms/chat_widget/; unset means none.
    chat_widget_provider: str | None = None
    # The captcha platform sign up checks, in the browser and the server; unset means none.
    captcha_provider: str | None = None
    # The video file in web/platforms/video/ the browser loads; unset means none.
    video_provider: str | None = None
    # The maps file in web/platforms/maps/ the browser loads; unset means none.
    maps_provider: str | None = None
    # The feature flag file in web/platforms/flags/ the browser loads; unset means none.
    flags_provider: str | None = None
    # The posts file in web/platforms/content/, read by the web server itself; unset means none.
    content_provider: str | None = None
    # The booking file in web/platforms/scheduling/ the browser loads; unset means none.
    scheduling_provider: str | None = None
    # The outside form file in web/platforms/forms/ the browser loads; unset means none.
    forms_provider: str | None = None
    # The comments file in web/platforms/comments/ the browser loads; unset means none.
    comments_provider: str | None = None

    # The platform in app/platforms/inbox/ that receives mail for the app. Empty means off.
    inbox_provider: str | None = None
    # Comma-separated addresses that receive mail for the app. Empty means none.
    mail_addresses: str = ""
    # The address that mail for the app is forwarded to. Empty means no forwarding.
    mail_forward_to: str | None = None

    # Turns the personal assistant on; it also needs ASSISTANT_OWNER_EMAIL.
    assistant_enabled: bool = False
    # The email address of the assistant's owner; unset keeps the assistant off.
    assistant_owner_email: str | None = None
    # The model name the assistant uses.
    assistant_model: str = "claude-haiku-5-5"
    # Each person's starting assistant spend limit a day, in US dollars; 0 means none.
    assistant_daily_limit_usd: Decimal = Field(default=Decimal(1), ge=0)
    # The most any person may set their own daily limit to. Unset, there is no cap.
    assistant_max_limit_usd: Decimal | None = Field(default=None, ge=0)
    # The OAuth client id for the assistant's Google connection; unset means it cannot connect.
    assistant_google_client_id: str | None = None
    # The OAuth client secret for the Google connection; unset means it cannot connect.
    assistant_google_client_secret: SecretStr | None = None
    # The secret that seals Google refresh tokens in the database; empty means no connecting.
    assistant_key: SecretStr = SecretStr("")
    # The time zone name, such as Asia/Kolkata, that the assistant reads and shows times in.
    assistant_timezone: Annotated[str, AfterValidator(_zone)] = "Asia/Kolkata"
    # The assistant's own Chrome, see docs/assistant.md "The browser". Empty means off.
    assistant_browser_url: Annotated[str, AfterValidator(_browser)] = ""
    # The token of the assistant's Telegram bot; unset means no Telegram.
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
    # The most automation runs one team may start in a day; 0 means none.
    automation_runs_a_day: int = Field(default=1000, ge=0)
    # The most automation emails a day for a team without pro; 0 means none.
    free_team_automation_emails: int = Field(default=20, ge=0)
    # The most automation emails a day for a team with pro; 0 means none.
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
