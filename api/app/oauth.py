import base64
import hashlib
import hmac
import logging
import pkgutil
import secrets
from datetime import UTC, datetime
from importlib import import_module
from typing import Annotated

from fastapi import APIRouter, Cookie, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import cookie_is_secure, lock_user, start_session
from app.config import AppSettings, Settings
from app.db import Session
from app.models import EmailLink, LoginSession, ProviderIdentity, User
from app.platforms import PlatformError
from app.platforms import signin as signin_platforms
from app.platforms.signin import Profile, Provider

router = APIRouter(prefix="/api/auth/oauth")
logger = logging.getLogger(__name__)
COOKIE = "oauth_state"
COOKIE_PATH = "/api/auth/oauth"
# Holds the provider, the state and the PKCE verifier, separated by dots that none of them contains.
Cookied = Annotated[str | None, Cookie(alias=COOKIE)]


def configured() -> dict[str, Provider]:
    found: dict[str, Provider] = {}
    for module_info in pkgutil.iter_modules(signin_platforms.__path__):
        module = import_module(f"{signin_platforms.__name__}.{module_info.name}")
        provider: Provider | None = module.connect(module_info.name)
        if provider is not None:
            found[module_info.name] = provider
    return found


def redirect_uri(settings: Settings, provider: str) -> str:
    return f"{settings.web_origin}/api/auth/oauth/{provider}/callback"


def challenge_for(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def clear_cookie(response: RedirectResponse, settings: Settings) -> None:
    response.delete_cookie(
        COOKIE, path=COOKIE_PATH, httponly=True, samesite="lax", secure=cookie_is_secure(settings)
    )


def fail(settings: Settings, problem: str) -> RedirectResponse:
    response = RedirectResponse(f"/login?problem={problem}", status_code=303)
    clear_cookie(response, settings)
    return response


async def attach(session: AsyncSession, provider: str, profile: Profile) -> User:
    """Finds or makes the account for a verified email and links the provider to it."""
    now = datetime.now(UTC)
    # A new account is made confirmed; two parallel callbacks then meet on the same row.
    await session.execute(
        insert(User)
        .values(email=profile.email, email_confirmed_at=now)
        .on_conflict_do_nothing(index_elements=[User.email])
    )
    user = await lock_user(session, User.email == profile.email)
    assert user is not None
    if user.email_confirmed_at is None:
        # Nobody has proved this email, so whoever set up the account before loses its access.
        user.password_hash = None
        await session.execute(delete(LoginSession).where(LoginSession.user_id == user.id))
        await session.execute(delete(EmailLink).where(EmailLink.user_id == user.id))
        user.email_confirmed_at = now
    await session.execute(
        insert(ProviderIdentity)
        .values(provider=provider, subject=profile.subject, user_id=user.id)
        .on_conflict_do_nothing()
    )
    return user


@router.get("/{provider}", status_code=303)
async def start(provider: str, request: Request, settings: AppSettings) -> RedirectResponse:
    found: Provider | None = request.app.state.sign_in.get(provider)
    if found is None:
        raise HTTPException(404, "That sign-in is not set up.")
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(32)
    response = RedirectResponse(
        found.authorize_url(state, challenge_for(verifier), redirect_uri(settings, provider)),
        status_code=303,
    )
    response.set_cookie(
        COOKIE,
        f"{provider}.{state}.{verifier}",
        max_age=600,
        path=COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=cookie_is_secure(settings),
    )
    return response


@router.get("/{provider}/callback")
async def callback(
    provider: str,
    request: Request,
    session: Session,
    settings: AppSettings,
    oauth_state: Cookied = None,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    found: Provider | None = request.app.state.sign_in.get(provider)
    cookie = (oauth_state or "").split(".")
    if found is None or state is None or len(cookie) != 3:
        return fail(settings, "failed")
    started, expected, verifier = cookie
    if started != provider or not hmac.compare_digest(expected.encode(), state.encode()):
        return fail(settings, "failed")
    if error == "access_denied":
        return fail(settings, "cancelled")
    if error is not None or code is None:
        return fail(settings, "failed")
    try:
        profile = await found.profile(
            request.app.state.http, code, verifier, redirect_uri(settings, provider)
        )
    except PlatformError as failure:
        logger.warning(
            "Sign-in failed: platform=%s status=%s code=%s",
            failure.platform,
            failure.http_status,
            failure.code,
        )
        return fail(settings, "failed")
    known = await session.scalar(
        select(User)
        .join(ProviderIdentity, ProviderIdentity.user_id == User.id)
        .where(ProviderIdentity.provider == provider, ProviderIdentity.subject == profile.subject)
    )
    if known is None:
        if not profile.email or not profile.email_verified:
            return fail(settings, "unverified")
        known = await attach(session, provider, profile)
    response = RedirectResponse("/", status_code=303)
    clear_cookie(response, settings)
    await start_session(session, known, settings, response)
    return response
