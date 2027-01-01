"""The Google APIs the assistant uses, through one small client over httpx.

A person's grant is a refresh token for one service, mail or calendar, sealed in the database.
Each call first gets an access token from it. A read is tried again once; a write never is,
because it may already have happened.
"""

import logging
from time import monotonic
from typing import Any, Literal
from urllib.parse import urlencode
from uuid import UUID

import httpx
from cryptography.fernet import InvalidToken
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app import seal as sealing
from app.assistant.budget import Sessions
from app.assistant.gate import Failed
from app.config import Settings
from app.models import AssistantGrant

log = logging.getLogger("app.assistant")
Service = Literal["mail", "calendar"]
SERVICES: tuple[Service, ...] = ("mail", "calendar")
SCOPES: dict[Service, str] = {
    "mail": "https://www.googleapis.com/auth/gmail.modify",
    "calendar": "https://www.googleapis.com/auth/calendar.events",
}
BASES: dict[Service, str] = {
    "mail": "https://gmail.googleapis.com/gmail/v1/users/me/",
    "calendar": "https://www.googleapis.com/calendar/v3/",
}
AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
REVOKE = "https://oauth2.googleapis.com/revoke"
TIMEOUT = httpx.Timeout(15.0)
PURPOSE = "assistant google grant"
NOT_CONNECTED = "Connect Google on the Assistant page first."
GONE = "Google no longer lets the assistant use this. Connect again on the Assistant page."
NO_TOKEN = "Google did not give a token to use the account. Nothing was done."
# A token is not used in its last minute, so no call starts with one about to end.
MARGIN = 60.0
# Per person and service: the sealed grant it came from, the token, and when to stop using it.
# Kept in this process only; a disconnect also ends it, because the grant row is then gone.
_tokens: dict[tuple[UUID, Service], tuple[str, str, float]] = {}


class Google:
    def __init__(self, http: httpx.AsyncClient, sessions: Sessions, settings: Settings) -> None:
        self.http = http
        self.sessions = sessions
        self.settings = settings

    def _client(self) -> dict[str, str]:
        secret = self.settings.assistant_google_client_secret
        return {
            "client_id": self.settings.assistant_google_client_id or "",
            "client_secret": secret.get_secret_value() if secret else "",
        }

    def authorize_url(self, service: Service, state: str, challenge: str, redirect: str) -> str:
        """Only the one scope of this service is asked for. `prompt=consent` makes Google give a
        refresh token every time."""
        # The secret is sent only to Google's token address, never in a browser address.
        params = {
            "client_id": self.settings.assistant_google_client_id or "",
            "redirect_uri": redirect,
            "response_type": "code",
            "scope": SCOPES[service],
            "state": state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
        return f"{AUTHORIZE}?{urlencode(params)}"

    def seal_token(self, refresh_token: str, service: Service) -> str:
        key = self.settings.assistant_key.get_secret_value()
        return sealing.seal(key, _purpose(service), refresh_token)

    def open_token(self, sealed: str, service: Service) -> str:
        key = self.settings.assistant_key.get_secret_value()
        return sealing.unseal(key, _purpose(service), sealed)

    async def exchange(self, code: str, verifier: str, redirect: str) -> tuple[str, str] | None:
        """The refresh token for a code and the scopes Google says were given; None without one."""
        response = await self.http.post(
            TOKEN,
            data={
                **self._client(),
                "code": code,
                "code_verifier": verifier,
                "grant_type": "authorization_code",
                "redirect_uri": redirect,
            },
            timeout=TIMEOUT,
        )
        body = _body(response)
        refresh, scope = body.get("refresh_token"), body.get("scope", "")
        if (
            response.status_code != 200
            or not isinstance(refresh, str)
            or not isinstance(scope, str)
        ):
            return None
        return refresh, scope

    async def revoke(self, refresh_token: str) -> None:
        """Asks Google to end the grant. Best effort: a failure here must not keep it deleted."""
        try:
            await self.http.post(REVOKE, data={"token": refresh_token}, timeout=TIMEOUT)
        except httpx.HTTPError:
            log.warning("Google did not answer the revoke request.")

    async def _grant(self, session: AsyncSession, owner: UUID, service: Service) -> AssistantGrant:
        grant = await session.scalar(
            select(AssistantGrant).where(
                AssistantGrant.user_id == owner, AssistantGrant.service == service
            )
        )
        if grant is None:
            raise Failed(NOT_CONNECTED)
        if grant.gone:
            raise Failed(GONE)
        return grant

    def forget(self, owner: UUID, service: Service) -> None:
        _tokens.pop((owner, service), None)

    async def access(self, session: AsyncSession, owner: UUID, service: Service) -> str:
        """An access token for the person's grant, kept until a minute before it ends. Google's
        refusal marks the grant gone. Any other failure here is a `Failed`, before anything ran."""
        grant = await self._grant(session, owner, service)
        cached = _tokens.get((owner, service))
        if cached and cached[0] == grant.sealed and monotonic() < cached[2]:
            return cached[1]
        try:
            refresh = self.open_token(grant.sealed, service)
        except InvalidToken:
            raise Failed(GONE) from None
        try:
            response = await self.http.post(
                TOKEN,
                data={**self._client(), "refresh_token": refresh, "grant_type": "refresh_token"},
                timeout=TIMEOUT,
            )
        except httpx.HTTPError:
            raise Failed(NO_TOKEN) from None
        if response.status_code == 400 and _body(response).get("error") == "invalid_grant":
            await self._mark_gone(owner, service)
            raise Failed(GONE)
        token = _token(response)
        if token is None:
            raise Failed(NO_TOKEN)
        access_token, lasts = token
        _tokens[(owner, service)] = (grant.sealed, access_token, monotonic() + lasts - MARGIN)
        return access_token

    async def _mark_gone(self, owner: UUID, service: Service) -> None:
        # Its own transaction, because the tool's one is rolled back when it fails.
        async with self.sessions.begin() as session:
            await session.execute(
                update(AssistantGrant)
                .where(AssistantGrant.user_id == owner, AssistantGrant.service == service)
                .values(gone=True)
            )

    async def call(
        self,
        session: AsyncSession,
        owner: UUID,
        service: Service,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        """One request to the service. A 4xx answer means nothing was done, and is a `Failed`."""
        token = await self.access(session, owner, service)
        try:
            response = await self._request(method, service, path, token, json, params)
        except httpx.TransportError:
            if method != "GET":
                raise
            response = await self._request(method, service, path, token, json, params)
        if method == "GET" and response.status_code >= 500:
            response = await self._request(method, service, path, token, json, params)
        if 400 <= response.status_code < 500:
            raise Failed(f"Google refused it, status {response.status_code}.")
        response.raise_for_status()
        return response.json() if response.content else None

    async def _request(
        self,
        method: str,
        service: Service,
        path: str,
        token: str,
        json: dict[str, Any] | None,
        params: dict[str, str] | None,
    ) -> httpx.Response:
        return await self.http.request(
            method,
            BASES[service] + path,
            headers={"Authorization": f"Bearer {token}"},
            json=json,
            params=params,
            timeout=TIMEOUT,
        )


def _body(response: httpx.Response) -> dict[str, Any]:
    try:
        body: object = response.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


def _token(response: httpx.Response) -> tuple[str, float] | None:
    if response.status_code != 200:
        return None
    body = _body(response)
    access, lasts = body.get("access_token"), body.get("expires_in")
    if not isinstance(access, str) or not isinstance(lasts, int | float):
        return None
    return access, float(lasts)


def service_named(name: str) -> Service | None:
    for service in SERVICES:
        if service == name:
            return service
    return None


def _purpose(service: Service) -> str:
    return f"{PURPOSE} {service}"
