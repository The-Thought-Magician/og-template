"""Oracle IAM passwords over the server: the console password, SMTP, database, Swift and OAuth
client credentials. A password the cloud makes is shown once; a database password the caller
sends is hashed and never sent back; another user's credential is hidden."""

from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.auth import passwords
from app.cloud.identity.tables_oracle import OciUser
from app.config import Settings

from .identity_oracle_support import Api, make_admin, make_user, path, with_identity_on

DB_PASSWORD = "correct horse battery"


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    return with_identity_on(settings)


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    return await make_admin(cloud, http)


async def test_a_console_password_is_shown_once_reset_and_kept_hashed(
    admin: Api, cloud: FastAPI
) -> None:
    user = await make_user(admin)
    ui = path("users", user, "uiPassword")
    none_yet = await admin.send("GET", ui)
    assert none_yet.status_code == 404 and none_yet.json()["code"] == "NotAuthorizedOrNotFound"
    made = await admin.send("POST", ui)
    assert made.status_code == 200, made.text
    first = str(made.json()["password"])
    assert made.json()["lifecycleState"] == "ACTIVE"
    async with cloud.state.sessions.begin() as session:
        row = await session.get(OciUser, int(user.rpartition("..")[2]))
        assert row is not None and row.ui_password_hash is not None
        assert passwords.verify(first, row.ui_password_hash)
    info = await admin.send("GET", ui)
    assert info.status_code == 200 and "password" not in info.json()
    reset = await admin.send("POST", ui)
    second = str(reset.json()["password"])
    assert second != first
    async with cloud.state.sessions.begin() as session:
        row = await session.get(OciUser, int(user.rpartition("..")[2]))
        assert row is not None and row.ui_password_hash is not None
        assert not passwords.verify(first, row.ui_password_hash)
        assert passwords.verify(second, row.ui_password_hash)


async def test_an_smtp_credential_is_shown_once_and_listed_without_it(admin: Api) -> None:
    user = await make_user(admin, "app-mail")
    smtp = path("users", user, "smtpCredentials")
    made = await admin.send("POST", smtp, {"description": "relay"})
    assert made.status_code == 200, made.text
    row = made.json()
    assert row["id"].startswith("ocid1.smtpCredential.oc1..") and row["password"]
    assert row["username"] == "app-mail" and row["description"] == "relay"
    listed = await admin.send("GET", smtp)
    assert listed.json()[0]["username"] == "app-mail" and "password" not in listed.json()[0]
    renamed = await admin.send("PUT", f"{smtp}/{row['id']}", {"description": "ses"})
    assert renamed.status_code == 200 and renamed.json()["description"] == "ses"
    assert "password" not in renamed.json()
    deleted = await admin.send("DELETE", f"{smtp}/{row['id']}")
    assert deleted.status_code == 204
    assert (await admin.send("GET", smtp)).json() == []


async def test_a_database_password_is_hashed_and_never_sent_back(admin: Api) -> None:
    user = await make_user(admin)
    db = path("users", user, "dbCredentials")
    made = await admin.send("POST", db, {"password": DB_PASSWORD, "description": "reports"})
    assert made.status_code == 200, made.text
    assert "password" not in made.json()
    assert made.json()["description"] == "reports"
    listed = await admin.send("GET", db)
    assert len(listed.json()) == 1 and DB_PASSWORD not in listed.text
    deleted = await admin.send("DELETE", f"{db}/{made.json()['id']}")
    assert deleted.status_code == 204
    again = await admin.send("DELETE", f"{db}/{made.json()['id']}")
    assert again.status_code == 404


@pytest.mark.parametrize("body", [{}, {"password": ""}, {"password": "x" * 257}, {"password": 7}])
async def test_a_database_password_must_be_text_of_1_to_256(
    admin: Api, body: dict[str, Any]
) -> None:
    user = await make_user(admin)
    reply = await admin.send("POST", path("users", user, "dbCredentials"), body)
    assert reply.status_code == 400 and reply.json()["code"] == "InvalidParameter"


async def test_a_swift_password_is_shown_once_renamed_and_deleted(admin: Api) -> None:
    user = await make_user(admin, "app-swift")
    swift = path("users", user, "swiftPasswords")
    made = await admin.send("POST", swift, {"description": "object store"})
    assert made.status_code == 200 and made.json()["password"]
    row = made.json()
    assert row["id"].startswith("ocid1.swiftPassword.oc1..") and row["username"] == "app-swift"
    listed = await admin.send("GET", swift)
    assert "password" not in listed.json()[0]
    renamed = await admin.send("PUT", f"{swift}/{row['id']}", {"description": "backups"})
    assert renamed.json()["description"] == "backups"
    assert (await admin.send("DELETE", f"{swift}/{row['id']}")).status_code == 204


async def test_an_oauth_client_credential_is_reset_on_request_only(admin: Api) -> None:
    user = await make_user(admin)
    oauth = path("users", user, "oauth2ClientCredentials")
    made = await admin.send("POST", oauth, {"name": "app-client", "description": "ci"})
    assert made.status_code == 200, made.text
    row = made.json()
    assert row["id"].startswith("ocid1.oauth2ClientCredential.oc1..")
    assert row["name"] == "app-client" and row["password"]
    item = f"{oauth}/{row['id']}"
    kept = await admin.send("PUT", item, {"description": "ci-2"})
    assert kept.json()["description"] == "ci-2" and "password" not in kept.json()
    reset = await admin.send("PUT", item, {"isResetPassword": True})
    assert reset.json()["password"] != row["password"]
    bad_flag = await admin.send("PUT", item, {"isResetPassword": "yes"})
    assert bad_flag.status_code == 400 and bad_flag.json()["code"] == "InvalidParameter"
    listed = await admin.send("GET", oauth)
    assert listed.json()[0]["name"] == "app-client" and "password" not in listed.json()[0]
    assert (await admin.send("DELETE", item)).status_code == 204
    assert (await admin.send("PUT", item, {})).status_code == 404


async def test_a_password_of_another_user_is_hidden(admin: Api) -> None:
    owner = await make_user(admin, "app-ann")
    other = await make_user(admin, "app-bob")
    made = await admin.send("POST", path("users", owner, "smtpCredentials"), {})
    item = path("users", other, "smtpCredentials", made.json()["id"])
    assert (await admin.send("PUT", item, {"description": "x"})).status_code == 404
    assert (await admin.send("DELETE", item)).status_code == 404
