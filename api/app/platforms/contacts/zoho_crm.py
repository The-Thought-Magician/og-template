"""Zoho CRM contacts, upserted by Email, and notes. Zoho refuses a new contact without a last name.

The access token is renewed from a refresh token. ZOHO_CRM_URL and ZOHO_CRM_ACCOUNTS_URL pick
another data center than zoho.com.
https://www.zoho.com/crm/developer/docs/api/v8/upsert-records.html
https://www.zoho.com/crm/developer/docs/api/v8/create-notes.html
https://www.zoho.com/crm/developer/docs/api/v8/refresh.html"""

from datetime import UTC, datetime
from urllib.parse import quote

import httpx
from pydantic import SecretStr, field_validator

from app.platforms import (
    Platform,
    PlatformError,
    PlatformSettings,
    call,
    read_answer,
    secure_address,
    short_code,
)
from app.platforms.contacts import Contact, Contacts, known
from app.platforms.tokens import Tokens

PLATFORM = Platform(
    name="Zoho CRM",
    kind="backend",
    docs="https://www.zoho.com/crm/developer/docs/api/v8/upsert-records.html",
    tested="fake",
)


class Settings(PlatformSettings):
    zoho_crm_client_id: str
    zoho_crm_client_secret: SecretStr
    zoho_crm_refresh_token: SecretStr
    zoho_crm_url: str = "https://www.zohoapis.com"
    zoho_crm_accounts_url: str = "https://accounts.zoho.com"

    @field_validator("zoho_crm_url", "zoho_crm_accounts_url")
    @classmethod
    def secure(cls, value: str) -> str:
        return secure_address(value)


class ZohoCrm:
    def __init__(self, http: httpx.AsyncClient, settings: Settings) -> None:
        self.http = http
        self.settings = settings
        self.tokens = Tokens(
            PLATFORM.name,
            http,
            f"{settings.zoho_crm_accounts_url}/oauth/v2/token",
            lambda _now: {
                "refresh_token": settings.zoho_crm_refresh_token.get_secret_value(),
                "client_id": settings.zoho_crm_client_id,
                "client_secret": settings.zoho_crm_client_secret.get_secret_value(),
                "grant_type": "refresh_token",
            },
        )

    async def _post(self, path: str, body: object) -> str:
        """Send one record and return its id. A refusal can come inside a successful answer."""
        token = await self.tokens.get(datetime.now(UTC))
        request = self.http.build_request(
            "POST",
            f"{self.settings.zoho_crm_url}/crm/v8/{path}",
            json=body,
            headers={"Authorization": f"Zoho-oauthtoken {token}"},
        )
        response = await call(PLATFORM.name, self.http, request)
        if read_answer(PLATFORM.name, response, "data", 0, "status") != "success":
            code = short_code(response, ("data", "0", "code"))
            raise PlatformError(PLATFORM.name, response.status_code, code)
        return str(read_answer(PLATFORM.name, response, "data", 0, "details", "id"))

    async def save(self, contact: Contact) -> str:
        row = known(Email=contact.email, First_Name=contact.first_name, Last_Name=contact.last_name)
        body = {"data": [row], "duplicate_check_fields": ["Email"]}
        return await self._post("Contacts/upsert", body)

    async def add_note(self, contact_id: str, text: str) -> None:
        path = f"Contacts/{quote(contact_id, safe='')}/Notes"
        await self._post(path, {"data": [{"Note_Content": text}]})


def connect(http: httpx.AsyncClient) -> Contacts:
    return ZohoCrm(http, Settings.read())
