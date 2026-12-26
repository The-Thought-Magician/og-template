import base64
import hashlib
import hmac
import traceback
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs

import httpx
import pytest

from app.platforms.azure import Settings, blob_sas, shared_key, tokens

# Tokens: https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-client-creds-grant-flow
# Shared Key: https://learn.microsoft.com/en-us/rest/api/storageservices/authorize-with-shared-key
# SAS: https://learn.microsoft.com/en-us/rest/api/storageservices/create-service-sas
# Fixed expected values: azure-storage-blob 12.31.1, run once on 2026-12-26. Not a dependency.
KEY = base64.b64encode(b"test-only storage account key....").decode()
WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
BLOB = "https://myaccount.blob.core.windows.net/c/a%20b/%C3%BC+x.bin"


def signed(method: str, url: str, headers: dict[str, str], body: bytes) -> dict[str, str]:
    return shared_key(
        method,
        httpx.URL(url),
        headers,
        body,
        account="myaccount",
        account_key=KEY,
        when=WHEN,
    )


def of_text(text: str) -> str:
    digest = hmac.new(base64.b64decode(KEY), text.encode(), hashlib.sha256).digest()
    return base64.b64encode(digest).decode()


@pytest.mark.parametrize(
    ("body", "authorization"),
    [
        (bytes(range(256)), "SharedKey myaccount:2Eh7QWeTwAEuJQvmDqUgqU107Mc2sdH/fnbpWaPiaV4="),
        (b"", "SharedKey myaccount:tHttFcLnMXw93A4Z9r+vlWhXSeztH1lrkli1pGSCRAE="),
    ],
)
def test_signs_the_same_as_the_azure_library(body: bytes, authorization: str) -> None:
    headers = {
        "x-ms-blob-type": "BlockBlob",
        "Content-Type": "application/octet-stream",
        "x-ms-meta-a_b": "1",
        "x-ms-meta-a1": "2",
        "x-ms-meta-empty": "",
    }
    assert signed("PUT", BLOB + "?timeout=30&comp=block&blockid=YWI%3D", headers, body) == {
        "x-ms-date": "Fri, 02 Jan 2026 03:04:05 GMT",
        "x-ms-version": "2021-08-06",
        "Authorization": authorization,
    }


def test_joins_repeated_query_values_as_the_page_shows() -> None:
    url = (
        "https://myaccount.blob.core.windows.net/mycontainer?restype=container&comp=list"
        "&include=snapshots&include=metadata&include=uncommittedblobs&Marker="
    )
    text = (
        "GET\n\n\n\n\n\n\n\n\n\n\nbytes=0-9\n"
        "x-ms-date:Fri, 02 Jan 2026 03:04:05 GMT\nx-ms-version:2021-08-06\n"
        "/myaccount/mycontainer\ncomp:list\ninclude:metadata,snapshots,uncommittedblobs\n"
        "marker:\nrestype:container"
    )
    headers = signed("GET", url, {"Range": "bytes=0-9"}, b"")
    assert headers["Authorization"] == f"SharedKey myaccount:{of_text(text)}"


def test_makes_the_same_sas_as_the_azure_library() -> None:
    address = "https://myaccount.blob.core.windows.net/c/a%20b/%C3%BC%2B%26%3F%23%25.txt"
    made = blob_sas(
        httpx.URL(address),
        account="myaccount",
        account_key=KEY,
        permissions="cw",
        when=WHEN,
        expires=timedelta(minutes=15),
    )
    assert made.startswith(address + "?")
    assert dict(httpx.URL(made).params) == dict(
        httpx.QueryParams(
            "se=2026-01-02T03%3A19%3A05Z&sp=cw&spr=https&sv=2021-08-06&sr=b"
            "&sig=lEQsSsxwV3mPI2E99WjwmNNdSyBWiJLxJEFOGKZfYHg%3D"
        )
    )


def test_a_bad_account_key_is_not_shown() -> None:
    with pytest.raises(ValueError) as caught:
        blob_sas(
            httpx.URL(BLOB),
            account="myaccount",
            account_key="secret-key!",
            permissions="r",
            when=WHEN,
            expires=timedelta(minutes=1),
        )
    assert "secret-key" not in "".join(traceback.format_exception(caught.value))


async def test_asks_entra_for_a_token_as_the_page_shows(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("AZURE_TENANT_ID", "test-tenant")
    monkeypatch.setenv("AZURE_CLIENT_ID", "00001111-aaaa-2222-bbbb-3333cccc4444")
    monkeypatch.setenv("AZURE_CLIENT_SECRET", "hush-value")
    caplog.set_level("DEBUG")
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        body = {"token_type": "Bearer", "expires_in": 3599, "access_token": "hush-token"}
        return httpx.Response(200, json=body)

    settings = Settings.read()
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        cache = tokens(http, settings, "https://graph.microsoft.com/.default")
        assert await cache.get(WHEN) == "hush-token"

    assert sent[0].method == "POST"
    assert str(sent[0].url) == "https://login.microsoftonline.com/test-tenant/oauth2/v2.0/token"
    assert sent[0].headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(sent[0].content.decode()) == {
        "client_id": ["00001111-aaaa-2222-bbbb-3333cccc4444"],
        "scope": ["https://graph.microsoft.com/.default"],
        "client_secret": ["hush-value"],
        "grant_type": ["client_credentials"],
    }
    assert "hush" not in caplog.text + repr(settings) + repr(cache)


def test_a_download_address_can_set_the_name_and_type() -> None:
    disposition = "attachment; filename=\"a b.txt\"; filename*=UTF-8''a%20b%2B%C3%BC.txt"
    address = blob_sas(
        httpx.URL("https://acct.blob.core.windows.net/files/a%20b%2B%C3%BC.bin"),
        account="acct",
        account_key=base64.b64encode(b"test-account-key-test-account-key").decode(),
        permissions="r",
        when=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        expires=timedelta(minutes=10),
        content_disposition=disposition,
        content_type="application/octet-stream",
    )
    query = httpx.URL(address).params
    assert query["rscd"] == disposition
    assert query["rsct"] == "application/octet-stream"
    # azure-storage-blob generate_blob_sas, run once on 2026-12-26. It is not a dependency.
    assert query["sig"] == "mh3XRh1ZIuWw87TV2aVsnAdD/Bz/FsiF7KFBTp8wleg="
