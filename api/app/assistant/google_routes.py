"""Connecting and disconnecting the assistant's Google mail and calendar. Owner only.

The start and the callback follow `app/oauth.py`: a cookie holds the state and the PKCE verifier.
"""

import hmac
import logging
import secrets
from typing import Annotated

import httpx
from cryptography.fernet import InvalidToken
from fastapi import APIRouter, Cookie, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.assistant.access import Owner
from app.assistant.google_api import SCOPES, SERVICES, Google, Service, service_named
from app.auth import cookie_is_secure
from app.config import AppSettings, Settings
from app.db import Session
from app.models import AssistantGrant
from app.oauth import challenge_for

router = APIRouter(prefix="/api/assistant/google")
log = logging.getLogger("app.assistant")
COOKIE = "assistant_google"
COOKIE_PATH = "/api/assistant/google"
Cookied = Annotated[str | None, Cookie(alias=COOKIE)]
NOT_SET_UP = "Google is not set up for the assistant."
NEEDS_KEY = "Set ASSISTANT_KEY before connecting Google."


class Grant(BaseModel):
    service: Service
    connected: bool
    gone: bool


class Status(BaseModel):
    # Connecting is offered only when the client and the key are set.
    ready: bool
    grants: list[Grant]


def _google(request: Request, settings: Settings) -> Google:
    return Google(request.app.state.http, request.app.state.sessions, settings)


def _redirect(settings: Settings) -> str:
    return f"{settings.web_origin}/api/assistant/google/callback"


def _done(settings: Settings, outcome: str) -> RedirectResponse:
    response = RedirectResponse(f"/assistant?google={outcome}", status_code=303)
    response.delete_cookie(
        COOKIE, path=COOKIE_PATH, httponly=True, samesite="lax", secure=cookie_is_secure(settings)
    )
    return response


@router.get("")
async def status(owner: Owner, session: Session, settings: AppSettings) -> Status:
    rows = await session.scalars(select(AssistantGrant).where(AssistantGrant.user_id == owner.id))
    found = {row.service: row for row in rows}
    grants = [
        Grant(
            service=service,
            connected=service in found,
            gone=service in found and found[service].gone,
        )
        for service in SERVICES
    ]
    ready = bool(
        settings.assistant_google_client_id
        and settings.assistant_google_client_secret is not None
        and settings.assistant_key.get_secret_value()
    )
    return Status(ready=ready, grants=grants)


@router.get("/start", status_code=303)
async def start(
    service: Service,
    request: Request,
    owner: Owner,
    settings: AppSettings,
) -> RedirectResponse:
    if not settings.assistant_google_client_id or settings.assistant_google_client_secret is None:
        raise HTTPException(404, NOT_SET_UP)
    if not settings.assistant_key.get_secret_value():
        raise HTTPException(409, NEEDS_KEY)
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(32)
    google = _google(request, settings)
    url = google.authorize_url(service, state, challenge_for(verifier), _redirect(settings))
    response = RedirectResponse(url, status_code=303)
    response.set_cookie(
        COOKIE,
        f"{service}.{state}.{verifier}",
        max_age=600,
        path=COOKIE_PATH,
        httponly=True,
        samesite="lax",
        secure=cookie_is_secure(settings),
    )
    return response


@router.get("/callback")
async def callback(
    request: Request,
    owner: Owner,
    session: Session,
    settings: AppSettings,
    assistant_google: Cookied = None,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
) -> RedirectResponse:
    cookie = (assistant_google or "").split(".")
    if len(cookie) != 3 or state is None:
        return _done(settings, "failed")
    started, expected, verifier = cookie
    service = service_named(started)
    if service is None or not hmac.compare_digest(expected.encode(), state.encode()):
        return _done(settings, "failed")
    if error == "access_denied":
        return _done(settings, "cancelled")
    if error is not None or code is None:
        return _done(settings, "failed")
    google = _google(request, settings)
    try:
        granted = await google.exchange(code, verifier, _redirect(settings))
    except httpx.HTTPError:
        granted = None
    if granted is None:
        return _done(settings, "failed")
    refresh, scope = granted
    if SCOPES[service] not in scope.split():
        return _done(settings, f"{service}-not-ticked")
    sealed = google.seal_token(refresh, service)
    upsert = insert(AssistantGrant).values(user_id=owner.id, service=service, sealed=sealed)
    await session.execute(
        upsert.on_conflict_do_update(
            index_elements=[AssistantGrant.user_id, AssistantGrant.service],
            set_={"sealed": upsert.excluded.sealed, "gone": False},
        )
    )
    await session.commit()
    return _done(settings, f"{service}-connected")


@router.delete("/{service}")
async def disconnect(
    service: Service,
    request: Request,
    owner: Owner,
    session: Session,
    settings: AppSettings,
) -> Grant:
    """Revokes the grant at Google and deletes it here. Google's answer does not change that."""
    google = _google(request, settings)
    google.forget(owner.id, service)
    row = await session.get(AssistantGrant, (owner.id, service))
    if row is not None:
        if not row.gone:
            try:
                await google.revoke(google.open_token(row.sealed, service))
            except InvalidToken:
                log.warning("A sealed Google grant cannot be opened, so it is only deleted.")
        await session.delete(row)
        await session.commit()
    return Grant(service=service, connected=False, gone=False)
