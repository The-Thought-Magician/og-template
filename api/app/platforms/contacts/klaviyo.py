"""Klaviyo profiles, created or updated by email. Its API has no notes.

https://developers.klaviyo.com/en/reference/create_or_update_profile"""

import json
from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.contacts import Contact, Contacts, known

PLATFORM = Platform(
    name="Klaviyo",
    kind="backend",
    docs="https://developers.klaviyo.com/en/reference/create_or_update_profile",
    tested="fake",
)


class Settings(PlatformSettings):
    klaviyo_api_key: SecretStr


@dataclass(frozen=True)
class Klaviyo:
    http: httpx.AsyncClient
    settings: Settings

    async def save(self, contact: Contact) -> str:
        attributes = known(
            email=contact.email, first_name=contact.first_name, last_name=contact.last_name
        )
        key = self.settings.klaviyo_api_key.get_secret_value()
        request = self.http.build_request(
            "POST",
            "https://a.klaviyo.com/api/profile-import",
            content=json.dumps({"data": {"type": "profile", "attributes": attributes}}),
            headers={
                "Authorization": f"Klaviyo-API-Key {key}",
                "revision": "2026-10-15",
                "Content-Type": "application/vnd.api+json",
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        return str(read_answer(PLATFORM.name, response, "data", "id"))


def connect(http: httpx.AsyncClient) -> Contacts:
    return Klaviyo(http, Settings.read())
