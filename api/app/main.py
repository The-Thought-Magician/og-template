from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import auth
from app.config import AppSettings, Settings


class Config(BaseModel):
    app_name: str
    insights: bool
    payments: bool
    free_daily_limit: int
    pro_daily_limit: int


async def explain_invalid(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, RequestValidationError)
    first = error.errors()[0]
    field = first["loc"][-1]
    return JSONResponse({"detail": f"{field}: {first['msg']}"}, status_code=422)


def check_origin(request: Request, settings: AppSettings) -> None:
    if request.method != "POST" or request.url.path == "/api/billing/webhook":
        return
    if request.headers.get("origin") not in (None, settings.web_origin):
        raise HTTPException(403, "This request came from another site.")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()  # pyright: ignore[reportCallIssue]  (values come from the environment)
    engine = create_async_engine(settings.database_url)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        await engine.dispose()

    app = FastAPI(title=settings.app_name, lifespan=lifespan, dependencies=[Depends(check_origin)])
    app.state.settings = settings
    app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
    app.add_exception_handler(RequestValidationError, explain_invalid)
    app.include_router(auth.router)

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
        )

    return app
