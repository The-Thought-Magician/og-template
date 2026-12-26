"""Loops contacts, created or updated by email. Its API has no notes.

https://loops.so/docs/api-reference/update-contact"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.contacts import Contact, Contacts, known

PLATFORM = Platform(
    name="Loops",
    kind="backend",
    docs="https://loops.so/docs/api-reference/update-contact",
    tested="fake",
)


class Settings(PlatformSettings):
    loops_api_key: SecretStr


@dataclass(frozen=True)
class Loops:
    http: httpx.AsyncClient
    settings: Settings

    async def save(self, contact: Contact) -> str:
        request = self.http.build_request(
            "PUT",
            "https://app.loops.so/api/v1/contacts/update",
            json=known(
                email=contact.email, firstName=contact.first_name, lastName=contact.last_name
            ),
            headers={"Authorization": f"Bearer {self.settings.loops_api_key.get_secret_value()}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "success") is not True:
            raise PlatformError(PLATFORM.name, response.status_code)
        return str(read_answer(PLATFORM.name, response, "id"))


def connect(http: httpx.AsyncClient) -> Contacts:
    return Loops(http, Settings.read())
