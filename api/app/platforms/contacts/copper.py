"""Copper people, found by email and then created or updated, and notes.

Two saves of one new address at the same time can both try to create it.
https://developer.copper.com/people/list-people-search.html
https://developer.copper.com/people/create-a-new-person.html
https://developer.copper.com/people/update-a-person.html
https://developer.copper.com/activities/create-a-new-activity.html (type user 0 is a note)"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.contacts import Contact, Contacts, full_name

PLATFORM = Platform(
    name="Copper",
    kind="backend",
    docs="https://developer.copper.com/people/list-people-search.html",
    tested="fake",
)


class Settings(PlatformSettings):
    copper_access_token: SecretStr
    # The user who made the token.
    copper_user_email: str


@dataclass(frozen=True)
class Copper:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, path: str, body: object) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://api.copper.com/developer_api/v1/{path}",
            json=body,
            headers={
                "X-PW-AccessToken": self.settings.copper_access_token.get_secret_value(),
                "X-PW-Application": "developer_api",
                "X-PW-UserEmail": self.settings.copper_user_email,
            },
        )
        return await call(PLATFORM.name, self.http, request)

    async def _find(self, email: str) -> str | None:
        response = await self._send("POST", "people/search", {"emails": [email]})
        try:
            found = response.json()
            return str(found[0]["id"]) if found else None
        except (ValueError, LookupError, TypeError):
            raise PlatformError(PLATFORM.name, response.status_code, "unexpected_answer") from None

    async def save(self, contact: Contact) -> str:
        name = full_name(contact)
        found = await self._find(contact.email)
        if found is None:
            emails = [{"email": contact.email, "category": "work"}]
            # Copper needs a name for a new person.
            body = {"name": name or contact.email, "emails": emails}
            response = await self._send("POST", "people", body)
            return str(read_answer(PLATFORM.name, response, "id"))
        if name:
            await self._send("PUT", f"people/{int(found)}", {"name": name})
        return found

    async def add_note(self, contact_id: str, text: str) -> None:
        await self._send(
            "POST",
            "activities",
            {
                "parent": {"type": "person", "id": int(contact_id)},
                "type": {"category": "user", "id": 0},
                "details": text,
            },
        )


def connect(http: httpx.AsyncClient) -> Contacts:
    return Copper(http, Settings.read())
