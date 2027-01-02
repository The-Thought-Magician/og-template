"""The options each kind of cloud key takes, and the audiences of the Azure mail and AI keys."""

import json
from typing import cast

from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import auth
from app.cloud.auth import azure_tenant, box, public_url, server_secret
from app.cloud.keys import (
    ALL_OPTIONS,
    KEY_OPTIONS,
    make_azure,
    make_azure_text,
    make_google,
    make_oracle,
    refused_flags,
)
from app.cloud.mailai import azure_ai, azure_mail
from app.config import Settings
from app.models import CloudKey


def test_every_kind_has_its_options() -> None:
    assert set(KEY_OPTIONS) == {"amazon", "google", "azure", "azure-mail", "azure-ai", "oracle"}
    for options in KEY_OPTIONS.values():
        assert options <= set(ALL_OPTIONS)


def test_an_option_the_kind_takes_is_not_refused() -> None:
    assert refused_flags("amazon", {"mail": "ops@", "ai": "anthropic."}) == []
    assert refused_flags("google", {"ai": "gemini", "ai_user": "a@example.com"}) == []


def test_an_option_the_kind_does_not_take_is_named_with_its_flag() -> None:
    assert refused_flags("azure-mail", {"queues": "q"}) == ["--queues"]
    assert refused_flags("azure", {"ai_user": "a@example.com"}) == ["--ai-user"]
    assert refused_flags("google", {"mail": "ops@", "id": "x"}) == ["--mail", "--id"]


def test_an_option_left_out_is_never_refused() -> None:
    assert refused_flags("azure", {name: None for name in ALL_OPTIONS}) == []
    # An empty prefix is a value, so it is checked like any other.
    assert refused_flags("azure", {"mail": ""}) == ["--mail"]


def test_the_azure_mail_and_ai_audiences_are_the_table_entries() -> None:
    assert auth.KIND_AUDIENCE["azure-mail"] == azure_mail.AUDIENCE
    assert auth.KIND_AUDIENCE["azure-ai"] == azure_ai.AUDIENCE
    assert auth.AZURE_AUDIENCES["https://communication.azure.com/clients/.default"] == (
        azure_mail.AUDIENCE
    )
    assert auth.AZURE_AUDIENCES["https://cognitiveservices.azure.com/.default"] == (
        azure_ai.AUDIENCE
    )


class _FakeSession:
    """Takes what the key makers add, so a key is made without a database."""

    def __init__(self) -> None:
        self.added: list[CloudKey] = []

    def add(self, row: CloudKey) -> None:
        self.added.append(row)


def _fake() -> tuple[_FakeSession, AsyncSession]:
    fake = _FakeSession()
    return fake, cast(AsyncSession, fake)


async def test_a_google_key_file_points_at_our_token_address_and_keeps_its_limits(
    cloud_settings: Settings,
) -> None:
    fake, session = _fake()
    text = await make_google(
        session,
        cloud_settings,
        "s-",
        queues="q-",
        firestore="db-",
        bigtable="t-",
        network="n-",
    )
    file = json.loads(text)
    assert file["token_uri"] == f"{public_url(cloud_settings)}/google/token"
    (key,) = fake.added
    assert key.id == file["private_key_id"]
    assert (key.cloud, key.queue_prefix, key.secret_prefix, key.network_prefix) == (
        "google",
        "q-",
        "s-",
        "n-",
    )
    assert key.settings == {
        "client_email": file["client_email"],
        "project_id": "local",
        "firestore": "db-",
        "bigtable": "t-",
    }


async def test_a_google_key_made_with_no_option_may_use_none(cloud_settings: Settings) -> None:
    fake, session = _fake()
    await make_google(session, cloud_settings, None)
    (key,) = fake.added
    assert key.queue_prefix is None and key.secret_prefix is None
    assert key.settings == {"client_email": key.settings["client_email"], "project_id": "local"}


async def test_an_azure_key_is_a_client_with_an_encrypted_secret(cloud_settings: Settings) -> None:
    fake, session = _fake()
    text = await make_azure(session, cloud_settings, "s-", queues="q-", network="n-")
    tenant, client, secret, authority, bus = text.split("\n")
    assert tenant == f"AZURE_TENANT_ID={azure_tenant(cloud_settings)}"
    assert authority == f"AZURE_AUTHORITY_HOST={public_url(cloud_settings)}"
    (key,) = fake.added
    assert (key.cloud, key.id, key.queue_prefix, key.secret_prefix) == (
        "azure",
        client.removeprefix("AZURE_CLIENT_ID="),
        "q-",
        "s-",
    )
    assert key.network_prefix == "n-"
    assert key.secret is not None
    stored = box(server_secret(cloud_settings)).decrypt(key.secret).decode()
    assert stored == secret.removeprefix("AZURE_CLIENT_SECRET=")
    assert bus.endswith(f"SharedAccessKeyName={key.id};SharedAccessKey={stored}")


async def test_an_oracle_key_is_a_config_and_its_private_key(cloud_settings: Settings) -> None:
    fake, session = _fake()
    text = await make_oracle(session, cloud_settings, "s-", "q-", "g-", nosql="nx-")
    config, _, private = text.partition("\n\n")
    (key,) = fake.added
    values = dict(line.split("=", 1) for line in config.splitlines()[1:])
    assert key.id == f"{values['tenancy']}/{values['user']}/{values['fingerprint']}"
    assert (key.cloud, key.secret_prefix, key.queue_prefix, key.group_prefix) == (
        "oracle",
        "s-",
        "q-",
        "g-",
    )
    assert key.settings == {
        "tenancy": values["tenancy"],
        "user": values["user"],
        "region": cloud_settings.cloud_region,
        "table_prefix": "nx-",
    }
    assert private.startswith("-----BEGIN PRIVATE KEY-----")


async def test_an_oracle_key_made_without_a_table_prefix_has_none(
    cloud_settings: Settings,
) -> None:
    fake, session = _fake()
    await make_oracle(session, cloud_settings, None)
    (key,) = fake.added
    assert "table_prefix" not in key.settings


async def test_an_azure_mail_or_ai_key_is_made_with_its_own_cloud(cloud_settings: Settings) -> None:
    fake, session = _fake()
    mail = await make_azure_text(session, cloud_settings, "azure-mail", mail_prefix="m-")
    ai = await make_azure_text(
        session, cloud_settings, "azure-ai", ai_prefix="gpt-", ai_user_id=None
    )
    assert mail and ai and mail != ai
    assert [(row.cloud, row.mail_prefix, row.ai_prefix) for row in fake.added] == [
        ("azure-mail", "m-", None),
        ("azure-ai", None, "gpt-"),
    ]
