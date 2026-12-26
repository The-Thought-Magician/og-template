"""Freshsales contacts, upserted by email, and notes. FRESHSALES_URL is your account's, such as
https://domain.myfreshworks.com/crm/sales.

https://developers.freshworks.com/crm/api/"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, call, read_answer, secure_address
from app.platforms.contacts import Contact, Contacts, known

PLATFORM = Platform(
    name="Freshsales",
    kind="backend",
    docs="https://developers.freshworks.com/crm/api/",
    tested="fake",
)


class Settings(PlatformSettings):
    freshsales_api_key: SecretStr
    freshsales_url: str

    @field_validator("freshsales_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Freshsales:
    http: httpx.AsyncClient
    settings: Settings

    async def _post(self, path: str, body: object) -> httpx.Response:
        key = self.settings.freshsales_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            f"{self.settings.freshsales_url}/api/{path}",
            json=body,
            headers={"Authorization": f"Token token={key}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def save(self, contact: Contact) -> str:
        row = known(first_name=contact.first_name, last_name=contact.last_name)
        body = {"unique_identifier": {"emails": contact.email}, "contact": row}
        response = await self._post("contacts/upsert", body)
        return str(read_answer(PLATFORM.name, response, "contact", "id"))

    async def add_note(self, contact_id: str, text: str) -> None:
        note = {"description": text, "targetable_type": "Contact", "targetable_id": int(contact_id)}
        await self._post("notes", {"note": note})


def connect(http: httpx.AsyncClient) -> Contacts:
    return Freshsales(http, Settings.read())
