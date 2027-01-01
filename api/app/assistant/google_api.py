"""The Google APIs the assistant uses, through one small client over httpx.

A person's grant is a refresh token for one service, mail or calendar, sealed in the database.
Each call first gets an access token from it. A read is tried again once; a write never is,
because it may already have happened.
"""

import logging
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

    async def exchange(self, code: str, verifier: str, redirect: str) -> str | None:
        """The refresh token for a code, or None when Google does not give one."""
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
        token = response.json().get("refresh_token") if response.status_code == 200 else None
        return token if isinstance(token, str) else None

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

    async def access(self, session: AsyncSession, owner: UUID, service: Service) -> str:
        """A new access token for the person's grant. Google's refusal marks the grant gone."""
        grant = await self._grant(session, owner, service)
        try:
            refresh = self.open_token(grant.sealed, service)
        except InvalidToken:
            raise Failed(GONE) from None
        response = await self.http.post(
            TOKEN,
            data={**self._client(), "refresh_token": refresh, "grant_type": "refresh_token"},
            timeout=TIMEOUT,
        )
        if response.status_code == 400 and response.json().get("error") == "invalid_grant":
            await self._mark_gone(owner, service)
            raise Failed(GONE)
        response.raise_for_status()
        return str(response.json()["access_token"])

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
        attempts = 2 if method == "GET" else 1
        for attempt in range(attempts):
            last = attempt + 1 == attempts
            try:
                response = await self.http.request(
                    method,
                    BASES[service] + path,
                    headers={"Authorization": f"Bearer {token}"},
                    json=json,
                    params=params,
                    timeout=TIMEOUT,
                )
            except httpx.TransportError:
                if last:
                    raise
                continue
            if 400 <= response.status_code < 500:
                raise Failed(f"Google refused it, status {response.status_code}.")
            if response.status_code >= 500 and not last:
                continue
            response.raise_for_status()
            return response.json() if response.content else None


def service_named(name: str) -> Service | None:
    for service in SERVICES:
        if service == name:
            return service
    return None


def _purpose(service: Service) -> str:
    return f"{PURPOSE} {service}"
