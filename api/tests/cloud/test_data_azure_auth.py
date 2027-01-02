"""Sign-in strings, resource tokens and refusal shapes of the Azure data services."""

import base64
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import cast

import pytest
from pydantic import SecretStr

from app.cloud.data import azure_auth, azure_cosmos_auth, azure_errors
from app.config import Settings

NOW = datetime(2027, 1, 1, tzinfo=UTC)
SETTINGS = cast(Settings, SimpleNamespace(cloud_secret=SecretStr("k" * 40)))
DATE = "Sun, 01 Jan 2027 00:00:00 GMT"


def test_table_string_to_sign_layout() -> None:
    headers = {"x-ms-date": DATE, "x-ms-version": "2019-02-02", "content-type": "application/json"}
    text = azure_auth.string_to_sign("GET", "/acct/tbl()", "comp=x", headers, "acct")
    lines = text.split("\n")
    assert lines[0] == "GET"
    assert lines[2] == "application/json"
    assert lines[3] == DATE
    # The x-ms headers are not signed: the official client signs only the four lines above and the
    # resource. A path-style URI carries the account in its path, and the resource adds it again.
    assert lines[4] == "/acct/acct/tbl()?comp=x"
    assert len(lines) == 5


def test_cosmos_resource_link_and_type() -> None:
    assert azure_cosmos_auth.resource_of("/dbs/d/colls/c/docs") == ("docs", "dbs/d/colls/c")
    assert azure_cosmos_auth.resource_of("/dbs/d/colls/c/docs/x") == (
        "docs",
        "dbs/d/colls/c/docs/x",
    )
    assert azure_cosmos_auth.resource_of("/") == ("", "")


def test_cosmos_authorization_keeps_plus_signs() -> None:
    parts = azure_cosmos_auth.split_authorization("type%3Dmaster%26ver%3D1.0%26sig%3DA%2BB%3D")
    assert parts == {"type": "master", "ver": "1.0", "sig": "A+B="}


def test_master_signature_is_an_hmac_of_the_text() -> None:
    sig = azure_cosmos_auth.master_signature(b"k" * 32, "GET", "docs", "dbs/d", DATE, DATE)
    assert len(base64.b64decode(sig)) == 32


def test_resource_token_round_trip_and_expiry() -> None:
    token = azure_cosmos_auth.issue_resource(SETTINGS, "cosmos-a", "dbs/d", "Read", 60, NOW)
    body = azure_cosmos_auth._read_resource(SETTINGS, token, NOW)
    assert body["res"] == "dbs/d"
    assert body["mode"] == "Read"
    with pytest.raises(azure_errors.Failure):
        azure_cosmos_auth._read_resource(SETTINGS, token, NOW + timedelta(seconds=120))


def test_resource_token_with_a_changed_byte_is_refused() -> None:
    token = azure_cosmos_auth.issue_resource(SETTINGS, "cosmos-a", "dbs/d", "All", 60, NOW)
    payload, _, mac = token.partition(".")
    forged = payload[:-1] + ("A" if payload[-1] != "A" else "B") + "." + mac
    with pytest.raises(azure_errors.Failure):
        azure_cosmos_auth._read_resource(SETTINGS, forged, NOW)


def test_render_shapes() -> None:
    table = azure_errors.render(azure_errors.table("ResourceNotFound", "gone", 404), "rid")
    assert table.status_code == 404
    assert table.headers["x-ms-error-code"] == "ResourceNotFound"
    cosmos = azure_errors.render(azure_errors.cosmos("NotFound", "gone", 404), "rid")
    assert cosmos.headers["x-ms-activity-id"] == "rid"
    xml = azure_errors.render(azure_errors.table_xml("Bad", "no <here>", 400), "rid")
    assert b"<Code>Bad</Code>" in xml.body
    assert b"&lt;here&gt;" in xml.body
    assert azure_errors.render(azure_errors.cosmos("X", "y", 304), "rid").status_code == 304
