"""HubSpot contacts, upserted by email, and notes. Needs a private app's access token.

https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/guide
https://developers.hubspot.com/docs/api-reference/legacy/crm/activities/notes/guide
(202 is the documented note to contact association) and
https://developers.hubspot.com/docs/apps/legacy-apps/private-apps/overview (the Bearer token)."""

from dataclasses import dataclass
from datetime import UTC, datetime

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformError, PlatformSettings, call, read_answer
from app.platforms.contacts import Contact, Contacts, known

PLATFORM = Platform(
    name="HubSpot",
    kind="backend",
    docs="https://developers.hubspot.com/docs/api-reference/latest/crm/objects/contacts/guide",
    tested="fake",
)


class Settings(PlatformSettings):
    hubspot_access_token: SecretStr


@dataclass(frozen=True)
class Hubspot:
    http: httpx.AsyncClient
    settings: Settings

    async def _post(self, path: str, body: object) -> httpx.Response:
        request = self.http.build_request(
            "POST",
            f"https://api.hubapi.com/crm/{path}",
            json=body,
            headers={
                "Authorization": f"Bearer {self.settings.hubspot_access_token.get_secret_value()}"
            },
        )
        return await call(PLATFORM.name, self.http, request)

    async def save(self, contact: Contact) -> str:
        properties = known(
            email=contact.email, firstname=contact.first_name, lastname=contact.last_name
        )
        row = {"id": contact.email, "idProperty": "email", "properties": properties}
        response = await self._post("objects/2026-09/contacts/batch/upsert", {"inputs": [row]})
        # 207 means that some rows failed.
        if response.status_code == 207:
            raise PlatformError(PLATFORM.name, response.status_code)
        return str(read_answer(PLATFORM.name, response, "results", 0, "id"))

    async def add_note(self, contact_id: str, text: str) -> None:
        kind = {"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": 202}
        await self._post(
            "v3/objects/notes",
            {
                "properties": {"hs_timestamp": datetime.now(UTC).isoformat(), "hs_note_body": text},
                "associations": [{"to": {"id": contact_id}, "types": [kind]}],
            },
        )


def connect(http: httpx.AsyncClient) -> Contacts:
    return Hubspot(http, Settings.read())
