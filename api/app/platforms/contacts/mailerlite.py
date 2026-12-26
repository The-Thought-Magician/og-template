"""MailerLite subscribers, created or updated by email. Its API has no notes.

https://developers.mailerlite.com/docs/subscribers.html"""

from dataclasses import dataclass

import httpx
from pydantic import SecretStr

from app.platforms import Platform, PlatformSettings, call, read_answer
from app.platforms.contacts import Contact, Contacts, known

PLATFORM = Platform(
    name="MailerLite",
    kind="backend",
    docs="https://developers.mailerlite.com/docs/subscribers.html",
    tested="fake",
)


class Settings(PlatformSettings):
    mailerlite_api_key: SecretStr


@dataclass(frozen=True)
class Mailerlite:
    http: httpx.AsyncClient
    settings: Settings

    async def save(self, contact: Contact) -> str:
        body: dict[str, object] = {"email": contact.email}
        fields = known(name=contact.first_name, last_name=contact.last_name)
        if fields:
            body["fields"] = fields
        request = self.http.build_request(
            "POST",
            "https://connect.mailerlite.com/api/subscribers",
            json=body,
            headers={
                "Authorization": f"Bearer {self.settings.mailerlite_api_key.get_secret_value()}"
            },
        )
        response = await call(PLATFORM.name, self.http, request)
        return str(read_answer(PLATFORM.name, response, "data", "id"))


def connect(http: httpx.AsyncClient) -> Contacts:
    return Mailerlite(http, Settings.read())
