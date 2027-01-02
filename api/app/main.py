import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from anthropic import AsyncAnthropic
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import (
    accounts,
    ai_limits,
    alerts,
    auth,
    billing,
    files,
    live,
    logs,
    metrics,
    oauth,
    presence,
    talk,
    teams,
)
from app import ai as ai_routes
from app.assistant import google_routes
from app.assistant import routes as assistant
from app.assistant.browser import routes as browser_routes
from app.automations import routes as automation_routes
from app.automations import run as automation_run
from app.boards import boards, cards, details, rules, share, trello
from app.browser import Browser
from app.cloud.containers.driver import ContainerDriver
from app.cloud.containers.settings_containers import ContainerSettings
from app.config import AppSettings, Settings
from app.crm import assist as crm_assist
from app.crm import books as crm_books
from app.crm import duplicates as crm_duplicates
from app.crm import emails as crm_emails
from app.crm import imports as crm_imports
from app.crm import numbers as crm_numbers
from app.crm import pipeline as crm_pipeline
from app.crm import row_page as crm_row_page
from app.crm import tasks as crm_tasks
from app.crm import timeline as crm_timeline
from app.errors import capture as error_capture
from app.errors.ingest import router as errors_ingest
from app.errors.routes import router as errors_routes
from app.forms_app import apps as form_apps
from app.forms_app import builder as form_builder
from app.forms_app import confirm as form_confirm
from app.forms_app import draft as form_draft
from app.forms_app import embed as form_embed
from app.forms_app import progress as form_progress
from app.forms_app import results as form_results
from app.forms_app import uploads as form_uploads
from app.insights import routes as insights
from app.jobs import JOBS
from app.mailserver import start as mail_start
from app.meetings import parts as meeting_parts
from app.meetings import routes as meeting_routes
from app.meetings import tasks as meeting_tasks
from app.money import balances as money_balances
from app.money import bank_csv as money_bank_csv
from app.money import budgets as money_budgets
from app.money import categories as money_categories
from app.money import claims as money_claims
from app.money import entries as money_entries
from app.money import ledgers as money_ledgers
from app.money import read as money_read
from app.money import repeats as money_repeats
from app.money import summary as money_summary
from app.platforms import connect, payments
from app.platforms.ai_text import Writer
from app.platforms.alerts import Alert
from app.platforms.captcha import Checker
from app.platforms.contacts import Contacts
from app.platforms.email import Sender
from app.platforms.payments import Payments
from app.platforms.push import Pusher
from app.platforms.search import Search
from app.platforms.search.postgres import PostgresSearch
from app.platforms.sms import Texter
from app.platforms.storage import Storage
from app.platforms.transcribe import Transcriber
from app.platforms.vectors import Vectors
from app.platforms.vectors.postgres import PostgresVectors
from app.rate import HOUR, MINUTE, Window
from app.store import routes as store_routes
from app.store import tables_store as store_tables  # noqa: F401 - puts store_apps on Base
from app.store.settings_store import store_settings
from app.tables import (
    ask,
    book_change,
    book_undo,
    books,
    columns,
    csv_import,
    describe,
    export,
    form_send,
    form_share,
    forms,
    history,
    query,
    row_comments,
    row_files,
    rows,
    search,
    shared_views,
    summary,
    tables,
    view_share,
    views,
)

# The platforms cannot send our Origin, and their signature is checked instead.
WEBHOOKS = {"/api/billing/webhook", *(f"/api/billing/webhook/{name}" for name in payments.NAMES)}


class SignIn(BaseModel):
    id: str
    name: str


class Config(BaseModel):
    app_name: str
    insights: bool
    ai: bool
    boards: bool
    tables: bool
    forms_app: bool
    crm: bool
    meetings: bool
    talk: bool
    automations: bool
    automation_email: bool
    # Whether an email provider is set, so that a form app can ask for one answer an email.
    email: bool
    money: bool
    # True only for the owner, and only while STORE_ENABLED is true.
    store: bool = False
    teams: bool
    files: bool
    realtime: bool
    payments: bool
    invoices: bool
    portal: bool
    free_daily_limit: int
    pro_daily_limit: int
    pro_price: str | None
    sign_in: list[SignIn]
    platforms: dict[str, str]
    settings: dict[str, str]
    connect_sites: list[str]


async def explain_invalid(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    first = error.errors()[0]
    field = first["loc"][-1]
    return JSONResponse({"detail": f"{field}: {first['msg']}"}, status_code=422)


async def explain_crash(request: Request, error: Exception) -> JSONResponse:
    if request.app.state.alerts:
        request.app.state.alerts.report(crash_alert(request, error))
    # The crash capture never raises, so the answer below is the same with or without it.
    if request.app.state.settings.errors_enabled:
        await error_capture.capture_crash(
            request.app.state.sessions, request.app.state.settings, route_of(request), error
        )
    return JSONResponse({"detail": "Something went wrong. Try again."}, status_code=500)


def route_of(request: Request) -> str:
    # The route's template only: a path or a query can hold user data.
    return getattr(request.scope.get("route"), "path", "unmatched route")


def crash_alert(request: Request, error: Exception) -> Alert:
    # The route's template and the error's type only: a path, a query or a message can hold
    # user data.
    path = route_of(request)
    name = type(error).__name__
    return Alert(
        key=f"api:{name}:{path}",
        title="Unhandled API error",
        text=f"{request.method} {path} raised {name}.",
    )


def check_origin(request: Request, settings: AppSettings) -> None:
    if request.method not in ("POST", "DELETE") or request.url.path in WEBHOOKS:
        return
    if request.headers.get("origin") not in (None, settings.web_origin):
        raise HTTPException(403, "This request came from another site.")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    engine = create_async_engine(settings.database_url)

    # The timeout is short because the webhook and checkout hold a locked user row while they wait.
    http = httpx.AsyncClient(timeout=10)
    ai = None
    if settings.anthropic_api_key:
        ai = AsyncAnthropic(api_key=settings.anthropic_api_key, timeout=120, max_retries=1)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        # Our mail server starts only when MAILSERVER_ENABLED is true. A listener that cannot start
        # stops the app at start, so that the owner sees why.
        mail = await mail_start.begin(app.state.sessions)
        yield
        if mail:
            await mail.close()
        # An answer whose page was closed is still being written. One that failed must not stop
        # the closing steps below, so its error is taken here and not raised.
        await asyncio.gather(*app.state.turns, return_exceptions=True)
        if app.state.alerts:
            await app.state.alerts.drain()
        if app.state.logs:
            logs.remove(app.state.logs)
        if app.state.metrics:
            app.state.metrics.close()
        await app.state.http.aclose()
        if getattr(app.state, "container_driver", None) is not None:
            await app.state.container_driver.aclose()
        if app.state.ai:
            await app.state.ai.close()
        await engine.dispose()

    app = FastAPI(title=settings.app_name, lifespan=lifespan, dependencies=[Depends(check_origin)])
    app.state.settings = settings
    app.state.http = http
    app.state.ai = ai
    app.state.turns = set()
    name = settings.email_provider or (
        None if settings.web_origin.startswith("https://") else "outbox"
    )
    app.state.email = connect("email", name, http, Sender) if name else None
    if settings.payments_provider:
        # A chosen platform that cannot be connected stops the start, as for email.
        connect("payments", settings.payments_provider, http, Payments)
    # Reads the other payment platforms' secret:// settings now, so no request waits for them.
    billing.offered(http, settings)
    app.state.sms = (
        connect("sms", settings.sms_provider, http, Texter) if settings.sms_provider else None
    )
    app.state.transcriber = (
        connect("transcribe", settings.transcribe_provider, http, Transcriber)
        if settings.transcribe_provider
        else None
    )
    app.state.writer = (
        connect("ai_text", settings.ai_text_provider, http, Writer)
        if settings.ai_text_provider
        else None
    )
    app.state.contacts = (
        connect("contacts", settings.contacts_provider, http, Contacts)
        if settings.contacts_provider
        else None
    )
    app.state.push = (
        connect("push", settings.push_provider, http, Pusher) if settings.push_provider else None
    )
    if settings.storage_provider:
        app.state.storage = connect("storage", settings.storage_provider, http, Storage)
    app.state.live = live.configured(settings.realtime_provider, http)
    # Per person, in this process: talk recordings an hour, and presence at most once a second.
    app.state.talk_limit = Window(settings.talk_recordings_an_hour, HOUR)
    app.state.presence_limit = Window(1, 1.0)
    app.state.progress_limit = form_progress.windows()
    app.state.upload_limit = Window(form_uploads.UPLOADS_PER_MINUTE, MINUTE)
    app.state.errors_limit = Window(settings.errors_events_a_minute, MINUTE)
    app.state.captcha = (
        connect("captcha", settings.captcha_provider, http, Checker)
        if settings.captcha_provider
        else None
    )
    app.state.browser = Browser(
        app.state.storage if settings.storage_provider else None, app.state.live.platform
    )
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    if settings.search_provider == "postgres":
        # Our own is on the app's database, so it takes the sessions and no HTTP client.
        app.state.search = PostgresSearch(app.state.sessions)
    else:
        app.state.search = (
            connect("search", settings.search_provider, http, Search)
            if settings.search_provider
            else None
        )
    if settings.vectors_provider == "postgres":
        app.state.vectors = PostgresVectors(app.state.sessions)
    else:
        app.state.vectors = (
            connect("vectors", settings.vectors_provider, http, Vectors)
            if settings.vectors_provider
            else None
        )
    app.state.sign_in = oauth.configured()
    app.state.alerts = alerts.configured(settings, http, app.state.sessions)
    app.state.logs = logs.install(settings)
    app.state.metrics = metrics.install(settings)
    if app.state.metrics:
        app.add_middleware(metrics.Measured, metrics=app.state.metrics)
    app.add_exception_handler(RequestValidationError, explain_invalid)
    app.add_exception_handler(Exception, explain_crash)
    app.add_exception_handler(billing.PaymentFailed, billing.explain_payment_failure)
    app.include_router(auth.router)
    app.include_router(accounts.router)
    app.include_router(oauth.router)
    app.include_router(billing.router)
    if settings.insights_enabled:
        app.include_router(insights.router)
    if settings.ai_text_provider:
        app.include_router(ai_routes.router)
    if settings.ai_text_provider or settings.assistant_owner:
        app.include_router(ai_limits.router)
    if settings.teams:
        app.include_router(teams.router)
    if settings.boards_enabled:
        app.include_router(boards.router)
        app.include_router(cards.router)
        app.include_router(rules.router)
        app.include_router(details.router)
        app.include_router(share.router)
        app.include_router(trello.router)
        if settings.storage_provider:
            app.include_router(details.files_router)
    if settings.tables_enabled:
        app.include_router(books.router)
        app.include_router(tables.router)
        app.include_router(columns.router)
        app.include_router(rows.router)
        app.include_router(query.router)
        app.include_router(summary.router)
        app.include_router(views.router)
        app.include_router(view_share.router)
        app.include_router(shared_views.router)
        # Before the member's forms: /forms/show and /forms/send must not be read as a form's id.
        app.include_router(form_send.router)
        if settings.forms_enabled:
            app.include_router(form_confirm.router)
            app.include_router(form_progress.router)
            app.include_router(form_embed.router)
            if settings.storage_provider:
                app.include_router(form_uploads.router)
        app.include_router(forms.router)
        app.include_router(form_share.router)
        app.include_router(history.router)
        app.include_router(row_comments.router)
        app.include_router(search.router)
        app.include_router(export.router)
        app.include_router(csv_import.router)
        app.include_router(describe.router)
        app.include_router(book_change.router)
        app.include_router(book_undo.router)
        app.include_router(ask.router)
        if settings.storage_provider:
            app.include_router(row_files.files_router)
    if settings.forms_enabled:
        app.include_router(form_apps.router)
        app.include_router(form_builder.router)
        app.include_router(form_results.router)
        app.include_router(form_draft.router)
    if settings.crm_enabled:
        app.include_router(crm_books.router)
        app.include_router(crm_timeline.router)
        app.include_router(crm_tasks.router)
        app.include_router(crm_pipeline.router)
        app.include_router(crm_duplicates.router)
        app.include_router(crm_emails.router)
        app.include_router(crm_assist.router)
        app.include_router(crm_row_page.router)
        app.include_router(crm_numbers.router)
        app.include_router(crm_imports.router)
    if settings.storage_provider:
        app.include_router(files.router)
    if settings.meetings_enabled:
        app.include_router(meeting_routes.router)
        app.include_router(meeting_parts.router)
        app.include_router(meeting_tasks.router)
    if settings.errors_enabled:
        app.include_router(errors_ingest)
        app.include_router(errors_routes)
    if settings.assistant_owner:
        app.include_router(assistant.router)
        app.include_router(browser_routes.router)
        app.include_router(google_routes.router)
    if store_settings().store_enabled and settings.assistant_owner:
        app.include_router(store_routes.router)
        store_routes.register(app)
        # Off unless CLOUD_RUN_CONTAINERS is true; with it off the store's calls are refused in
        # plain words.
        if ContainerSettings().cloud_run_containers:
            app.state.container_driver = ContainerDriver(ContainerSettings())
    if settings.talk_enabled:
        app.include_router(talk.router)
    if settings.automations_enabled:
        # A change queues these jobs, so the web app must know them: fail at start if it does not.
        assert automation_run.RUN_JOB in JOBS and automation_run.TICK in JOBS
        app.include_router(automation_routes.router)
    if settings.money_enabled:
        app.include_router(money_ledgers.router)
        app.include_router(money_categories.router)
        app.include_router(money_entries.router)
        app.include_router(money_budgets.router)
        app.include_router(money_balances.router)
        app.include_router(money_repeats.router)
        app.include_router(money_claims.router)
        app.include_router(money_bank_csv.router)
        app.include_router(money_summary.router)
        app.include_router(money_read.router)
    if settings.realtime_provider:
        app.include_router(live.router)
        app.include_router(presence.router)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/config")
    async def config(token: auth.Token = None) -> Config:
        offered = billing.offered(app.state.http, settings)
        return Config(
            app_name=settings.app_name,
            insights=settings.insights_enabled,
            ai=settings.ai_text_provider is not None,
            boards=settings.boards_enabled,
            tables=settings.tables_enabled,
            forms_app=settings.forms_enabled,
            crm=settings.crm_enabled,
            meetings=settings.meetings_enabled,
            talk=settings.talk_enabled and app.state.transcriber is not None,
            automations=settings.automations_enabled,
            automation_email=settings.automation_email,
            email=app.state.email is not None,
            money=settings.money_enabled,
            store=await store_routes.visible_to(app.state.sessions, settings, token),
            teams=settings.teams,
            files=settings.storage_provider is not None,
            realtime=settings.realtime_provider is not None,
            payments=offered.payments,
            invoices=offered.invoices,
            portal=offered.portal,
            free_daily_limit=settings.free_daily_limit,
            pro_daily_limit=settings.pro_daily_limit,
            pro_price=settings.pro_price,
            sign_in=[
                SignIn(id=key, name=found.PLATFORM.name) for key, found in app.state.sign_in.items()
            ],
            platforms=settings.browser_platforms,
            settings=app.state.browser.settings,
            connect_sites=await app.state.browser.connect_sites(),
        )

    return app
