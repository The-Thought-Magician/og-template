import base64
import json
import traceback
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app.platforms.gcp import Settings, assertion, read_account, tokens

# https://developers.google.com/identity/protocols/oauth2/service-account
# The key was made for these tests only and opens nothing.
PEM = (Path(__file__).parent / "test_only_rsa_key.pem").read_text()
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
SCOPE = "https://www.googleapis.com/auth/cloud-platform"
ACCOUNT = {
    "client_email": "test@test-project.iam.gserviceaccount.com",
    "private_key_id": "test-key-id",
    "private_key": PEM,
    "token_uri": "https://oauth2.googleapis.com/token",
}
# Produced by google-auth 2.63.7 on 2026-12-26. It is not a dependency.
EXPECTED = (
    "eyJ0eXAiOiAiSldUIiwgImFsZyI6ICJSUzI1NiIsICJraWQiOiAidGVzdC1rZXktaWQifQ.eyJpYXQiOiAxNzY3MzIzMDQ"
    "1LCAiZXhwIjogMTc2NzMyNjY0NSwgImlzcyI6ICJ0ZXN0QHRlc3QtcHJvamVjdC5pYW0uZ3NlcnZpY2VhY2NvdW50LmNvb"
    "SIsICJhdWQiOiAiaHR0cHM6Ly9vYXV0aDIuZ29vZ2xlYXBpcy5jb20vdG9rZW4iLCAic2NvcGUiOiAiaHR0cHM6Ly93d3c"
    "uZ29vZ2xlYXBpcy5jb20vYXV0aC9jbG91ZC1wbGF0Zm9ybSJ9.AgI9nSJvKycpJNMLVdbcaNoaepaRpM4KVPIzX1GeRUv3"
    "V7LJ0osSyVfDNVQWp16CzA2iDG_zERnA5zLEhawr25Hmg_KEngMlPtryF1QS7eTzsFvQz_6N-GwGPrRhqGXP-QI9ofZX9M"
    "_qz6l3WNFOifAxL7b5Eh-MhmQR078FfAvT1tR88bIAIsQfDvlW2JEU33OMShddJNTzTmkD7FQJFEKvEoGWOhZZKzosus65"
    "Hz_PYAKzEJP7L9KFRSit5j7wIGVdlrbC1eYzgac_bc0TIlYnzA52j6FetZIVHScV1sd8ykgA7-AT6SCttt-jZw9a4zJGu9"
    "pC18B6vKUkYevwXg"
)


def key_file(tmp_path: Path, content: str) -> str:
    path = tmp_path / "account.json"
    path.write_text(content)
    return str(path)


def test_signs_the_same_jwt_as_google_auth(tmp_path: Path) -> None:
    account = read_account(key_file(tmp_path, json.dumps(ACCOUNT)))
    assert assertion(account, SCOPE, NOW) == EXPECTED
    assert "PRIVATE" not in repr(account)
    assert "private_key" not in repr(account)


async def test_trades_the_jwt_for_a_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", key_file(tmp_path, json.dumps(ACCOUNT)))
    caplog.set_level("DEBUG")
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"access_token": "secret-token", "expires_in": 3599})

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        assert await tokens(http, Settings.read(), SCOPE).get(NOW) == "secret-token"

    assert str(sent[0].url) == "https://oauth2.googleapis.com/token"
    assert sent[0].method == "POST"
    assert sent[0].headers["content-type"] == "application/x-www-form-urlencoded"
    assert parse_qs(sent[0].content.decode()) == {
        "grant_type": ["urn:ietf:params:oauth:grant-type:jwt-bearer"],
        "assertion": [EXPECTED],
    }
    assert "secret-token" not in caplog.text
    assert EXPECTED not in caplog.text


def other_kind_of_key() -> str:
    return (
        ec.generate_private_key(ec.SECP256R1())
        .private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
        .decode()
    )


@pytest.mark.parametrize(
    "content",
    [
        "not json secret-part",
        json.dumps(["secret-part"]),
        json.dumps({"client_email": "secret-part"}),
        json.dumps(ACCOUNT | {"private_key": "secret-part"}),
        json.dumps(ACCOUNT | {"private_key": None}),
        json.dumps(ACCOUNT | {"private_key": other_kind_of_key()}),
    ],
)
def test_a_bad_key_file_is_named_without_its_content(tmp_path: Path, content: str) -> None:
    with pytest.raises(ValueError) as caught:
        read_account(key_file(tmp_path, content))
    shown = "".join(traceback.format_exception(caught.value))
    assert "GOOGLE_APPLICATION_CREDENTIALS" in shown
    assert "secret-part" not in shown
    assert base64.b64encode(b"secret-part").decode() not in shown
    assert "PRIVATE KEY" not in shown


def test_a_missing_key_file_is_named(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="GOOGLE_APPLICATION_CREDENTIALS"):
        read_account(str(tmp_path / "none.json"))
