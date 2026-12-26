"""ActiveCampaign contacts, synced by email, and notes. ACTIVECAMPAIGN_URL is the account's API
address, such as https://youraccountname.api-us1.com.

https://developers.activecampaign.com/reference/sync-a-contacts-data
https://developers.activecampaign.com/reference/create-a-contact-note
https://developers.activecampaign.com/reference/authentication"""

from dataclasses import dataclass
from urllib.parse import quote

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import Platform, PlatformSettings, call, read_answer, secure_address
from app.platforms.contacts import Contact, Contacts, known

PLATFORM = Platform(
    name="ActiveCampaign",
    kind="backend",
    docs="https://developers.activecampaign.com/reference/sync-a-contacts-data",
    tested="fake",
)


class Settings(PlatformSettings):
    activecampaign_api_key: SecretStr
    activecampaign_url: str

    @field_validator("activecampaign_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


@dataclass(frozen=True)
class Activecampaign:
    http: httpx.AsyncClient
    settings: Settings

    async def _post(self, path: str, body: object) -> httpx.Response:
        request = self.http.build_request(
            "POST",
            f"{self.settings.activecampaign_url}/api/3/{path}",
            json=body,
            headers={"Api-Token": self.settings.activecampaign_api_key.get_secret_value()},
        )
        return await call(PLATFORM.name, self.http, request)

    async def save(self, contact: Contact) -> str:
        row = known(email=contact.email, firstName=contact.first_name, lastName=contact.last_name)
        response = await self._post("contact/sync", {"contact": row})
        return str(read_answer(PLATFORM.name, response, "contact", "id"))

    async def add_note(self, contact_id: str, text: str) -> None:
        path = f"contacts/{quote(contact_id, safe='')}/notes"
        await self._post(path, {"note": {"note": text}})


def connect(http: httpx.AsyncClient) -> Contacts:
    return Activecampaign(http, Settings.read())
