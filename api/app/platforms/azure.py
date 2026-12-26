"""Microsoft Entra tokens, Azure Storage Shared Key signatures and SAS addresses.

https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow
https://learn.microsoft.com/en-us/rest/api/storageservices/authorize-with-shared-key
https://learn.microsoft.com/en-us/rest/api/storageservices/create-service-sas
"""

import base64
import hashlib
import hmac
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from urllib.parse import parse_qsl, unquote, urlencode

import httpx
from pydantic import SecretStr

from app.platforms import PlatformSettings
from app.platforms.tokens import Tokens

VERSION = "2021-08-06"
# The order is fixed by the string to sign.
STANDARD_HEADERS = (
    "content-encoding",
    "content-language",
    "content-length",
    "content-md5",
    "content-type",
    "date",
    "if-modified-since",
    "if-match",
    "if-none-match",
    "if-unmodified-since",
    "range",
)


class Settings(PlatformSettings):
    azure_tenant_id: str
    azure_client_id: str
    azure_client_secret: SecretStr


def tokens(http: httpx.AsyncClient, settings: Settings, scope: str) -> Tokens:
    """Tokens for one resource. `scope` ends in /.default."""
    return Tokens(
        "Microsoft Entra ID",
        http,
        f"https://login.microsoftonline.com/{settings.azure_tenant_id}/oauth2/v2.0/token",
        lambda _now: {
            "client_id": settings.azure_client_id,
            "scope": scope,
            "client_secret": settings.azure_client_secret.get_secret_value(),
            "grant_type": "client_credentials",
        },
    )


def shared_key(
    method: str,
    url: httpx.URL,
    headers: Mapping[str, str],
    body: bytes,
    *,
    account: str,
    account_key: str,
    when: datetime,
) -> dict[str, str]:
    """Return the headers that sign a Blob, Queue or File request. Add them to its own."""
    added = {"x-ms-date": format_datetime(when.astimezone(UTC), usegmt=True)}
    added["x-ms-version"] = VERSION
    sent = {name.lower(): value for name, value in (dict(headers) | added).items()}
    sent["content-length"] = str(len(body)) if body else ""
    # Microsoft's page asks to shrink runs of spaces, but its own library signs the value as sent.
    canonical_headers = "".join(
        f"{name}:{sent[name].strip()}\n"
        for name in sorted(sent, key=_header_order)
        if name.startswith("x-ms-")
    )
    query: dict[str, list[str]] = {}
    for name, value in parse_qsl(url.query.decode(), keep_blank_values=True):
        query.setdefault(name.lower(), []).append(value)
    resource = f"/{account}{url.raw_path.decode().partition('?')[0]}" + "".join(
        f"\n{name}:{','.join(sorted(query[name]))}" for name in sorted(query)
    )
    string_to_sign = "\n".join(
        [method, *(sent.get(name, "") for name in STANDARD_HEADERS), canonical_headers + resource]
    )
    signature = _signature(account_key, string_to_sign)
    return added | {"Authorization": f"SharedKey {account}:{signature}"}


def blob_sas(
    url: httpx.URL,
    *,
    account: str,
    account_key: str,
    permissions: str,
    when: datetime,
    expires: timedelta,
    content_disposition: str = "",
    content_type: str = "",
) -> str:
    """Return the blob's address with a SAS. Treat it as a secret.

    Permissions are "r" to download and "cw" to upload.
    The content disposition and type replace the blob's own on a download.
    An upload is a PUT with the header x-ms-blob-type: BlockBlob.
    """
    expiry = f"{(when + expires).astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}"
    string_to_sign = "\n".join(
        [
            permissions,
            "",  # start: left out, so a slow clock does not reject the address
            expiry,
            f"/blob/{account}{unquote(url.raw_path.decode().partition('?')[0])}",
            "",  # stored access policy
            "",  # IP range
            "https",
            VERSION,
            "b",
            "",  # snapshot time
            "",  # encryption scope
            "",  # Cache-Control of the response
            content_disposition,
            "",  # Content-Encoding
            "",  # Content-Language
            content_type,
        ]
    )
    overrides = {"rscd": content_disposition, "rsct": content_type}
    query = urlencode(
        {
            **{name: value for name, value in overrides.items() if value},
            "sv": VERSION,
            "spr": "https",
            "se": expiry,
            "sr": "b",
            "sp": permissions,
            "sig": _signature(account_key, string_to_sign),
        }
    )
    return f"{url.copy_with(query=None)}?{query}"


def _header_order(name: str) -> tuple[str, list[int]]:
    # Not plain text order: the service first ignores hyphens and puts "_" before digits.
    hyphens = [-place for place, char in enumerate(name) if char == "-"]
    return name.replace("-", "").replace("_", " "), hyphens


def _signature(account_key: str, message: str) -> str:
    key = base64.b64decode(account_key)
    return base64.b64encode(hmac.new(key, message.encode(), hashlib.sha256).digest()).decode()
