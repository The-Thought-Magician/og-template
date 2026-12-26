from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
from anthropic import AsyncAnthropic
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import auth, billing
from app.config import AppSettings, Settings
from app.insights import routes as insights
from app.platforms import load
from app.platforms.email import Sender


class Config(BaseModel):
    app_name: str
    insights: bool
    payments: bool
    free_daily_limit: int
    pro_daily_limit: int
    pro_price: str | None


async def explain_invalid(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    first = error.errors()[0]
    field = first["loc"][-1]
    return JSONResponse({"detail": f"{field}: {first['msg']}"}, status_code=422)


async def explain_crash(_: Request, __: Exception) -> JSONResponse:
    return JSONResponse({"detail": "Something went wrong. Try again."}, status_code=500)


def connect_email(settings: Settings, http: httpx.AsyncClient) -> Sender | None:
    name = settings.email_provider
    if name is None and not settings.web_origin.startswith("https://"):
        name = "outbox"
    if name is None:
        return None
    try:
        return load("email", name).connect(http)
    except ValidationError as error:
        # Only the names are shown: a value could be a key.
        names = sorted({str(item["loc"][-1]).upper() for item in error.errors()})
        raise ValueError(f"Set these email settings: {', '.join(names)}.") from None


def check_origin(request: Request, settings: AppSettings) -> None:
    if request.method != "POST" or request.url.path == "/api/billing/webhook":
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
        yield
        await app.state.http.aclose()
        if app.state.ai:
            await app.state.ai.close()
        await engine.dispose()

    app = FastAPI(title=settings.app_name, lifespan=lifespan, dependencies=[Depends(check_origin)])
    app.state.settings = settings
    app.state.http = http
    app.state.ai = ai
    app.state.email = connect_email(settings, http)
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    app.add_exception_handler(RequestValidationError, explain_invalid)
    app.add_exception_handler(Exception, explain_crash)
    app.add_exception_handler(billing.PaymentFailed, billing.explain_payment_failure)
    app.include_router(auth.router)
    app.include_router(billing.router)
    if settings.insights_enabled:
        app.include_router(insights.router)

    @app.get("/api/health")
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/config")
    async def config() -> Config:
        return Config(
            app_name=settings.app_name,
            insights=settings.insights_enabled,
            payments=settings.payments_ready,
            free_daily_limit=settings.free_daily_limit,
            pro_daily_limit=settings.pro_daily_limit,
            pro_price=settings.pro_price,
        )

    return app
