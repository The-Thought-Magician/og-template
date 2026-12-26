"""Attio people, upserted by email address, and notes.

https://docs.attio.com/rest-api/endpoint-reference/people/upsert-a-person-record
https://docs.attio.com/rest-api/endpoint-reference/notes/create-a-note"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.contacts import Contact, Contacts, full_name, known

PLATFORM = Platform(
    name="Attio",
    kind="backend",
    docs="https://docs.attio.com/rest-api/endpoint-reference/people/upsert-a-person-record",
    tested="fake",
)


class Settings(PlatformSettings):
    attio_api_key: SecretStr


@dataclass(frozen=True)
class Attio:
    http: httpx.AsyncClient
    settings: Settings

    async def _send(self, method: str, path: str, data: object) -> httpx.Response:
        request = self.http.build_request(
            method,
            f"https://api.attio.com/v2/{path}",
            json={"data": data},
            headers={"Authorization": f"Bearer {self.settings.attio_api_key.get_secret_value()}"},
        )
        return await call(PLATFORM.name, self.http, request)

    async def save(self, contact: Contact) -> str:
        values: dict[str, object] = {"email_addresses": [contact.email]}
        name = known(
            first_name=contact.first_name,
            last_name=contact.last_name,
            full_name=full_name(contact),
        )
        if name:
            values["name"] = [name]
        path = "objects/people/records?matching_attribute=email_addresses"
        response = await self._send("PUT", path, {"values": values})
        return str(read_answer(PLATFORM.name, response, "data", "id", "record_id"))

    async def add_note(self, contact_id: str, text: str) -> None:
        await self._send(
            "POST",
            "notes",
            {
                "parent_object": "people",
                "parent_record_id": contact_id,
                "title": "Note",
                "format": "plaintext",
                "content": text,
            },
        )


def connect(http: httpx.AsyncClient) -> Contacts:
    return Attio(http, Settings.read())
