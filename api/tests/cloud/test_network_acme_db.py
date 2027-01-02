"""The ACME account key in the database: one key per directory and contact address, sealed with
CLOUD_SECRET, made once when two writers ask at the same time, and used by a certificate call
that takes the ACME path. The ACME server is the fake of acme_support.py; no real server is
called."""

import asyncio
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI
from sqlalchemy import delete, func, select

from app.cloud.network import acme_account, authority
from app.cloud.network.settings_acme import AcmeSettings
from app.cloud.network.tables_acme import NetworkAcmeAccount
from app.cloud.network.tables_azure import AzureAuthority

from .acme_support import DIR, NAMES, FakeCA

SECRET_TEXT = "s" * 40


@pytest.fixture
async def sessions(cloud: FastAPI) -> AsyncIterator[Any]:
    """The server's session factory, with the account table empty first."""
    async with cloud.state.sessions.begin() as session:
        await session.execute(delete(NetworkAcmeAccount))
    yield cloud.state.sessions


@pytest.fixture
def acme_cfg(monkeypatch: pytest.MonkeyPatch) -> AcmeSettings:
    found = AcmeSettings(
        network_acme_directory=DIR, network_acme_email="", network_acme_poll_seconds=0.0
    )
    monkeypatch.setattr(authority, "_secret", SECRET_TEXT)
    monkeypatch.setattr(authority, "acme_settings", lambda: found)
    return found


async def _count(sessions: Any) -> int:
    async with sessions.begin() as session:
        return int(
            (
                await session.execute(select(func.count()).select_from(NetworkAcmeAccount))
            ).scalar_one()
        )


async def test_the_account_key_is_made_once_and_kept_sealed(
    sessions: Any, acme_cfg: AcmeSettings
) -> None:
    box = authority._box()
    async with sessions.begin() as session:
        first = await acme_account.account_key(session, box, acme_cfg)
    async with sessions.begin() as session:
        second = await acme_account.account_key(session, box, acme_cfg)
    assert first == second
    assert first.startswith("-----BEGIN PRIVATE KEY-----")
    assert await _count(sessions) == 1
    async with sessions.begin() as session:
        row = await session.get(NetworkAcmeAccount, (DIR, ""))
    assert row is not None
    assert first.encode() not in row.key_sealed, "the key is not stored in plain text"


async def test_two_writers_at_once_make_one_key(sessions: Any, acme_cfg: AcmeSettings) -> None:
    box = authority._box()

    async def one() -> str:
        async with sessions.begin() as session:
            return await acme_account.account_key(session, box, acme_cfg)

    keys = await asyncio.gather(one(), one())
    assert keys[0] == keys[1]
    assert await _count(sessions) == 1


async def test_another_contact_address_gets_its_own_key(
    sessions: Any, acme_cfg: AcmeSettings
) -> None:
    box = authority._box()
    other = acme_cfg.model_copy(update={"network_acme_email": "owner@example.com"})
    async with sessions.begin() as session:
        plain = await acme_account.account_key(session, box, acme_cfg)
    async with sessions.begin() as session:
        mailed = await acme_account.account_key(session, box, other)
    assert plain != mailed
    assert await _count(sessions) == 2


async def test_a_certificate_call_takes_the_acme_path_and_keeps_the_account(
    sessions: Any, acme_cfg: AcmeSettings, monkeypatch: pytest.MonkeyPatch
) -> None:
    ca = FakeCA(offer=("http-01",))
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        acme_account.httpx, "AsyncClient", lambda **kw: real_client(transport=ca.transport(), **kw)
    )

    async with sessions.begin() as session:
        cert_pem, key_pem, chain_pem = await authority.issue_keyed(session, NAMES, 30)
    assert cert_pem.startswith("-----BEGIN CERTIFICATE-----")
    assert key_pem.startswith("-----BEGIN PRIVATE KEY-----")
    assert chain_pem.count("BEGIN CERTIFICATE") == 1
    assert await _count(sessions) == 1


def test_no_secret_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(authority, "_secret", None)
    with pytest.raises(RuntimeError, match="no secret"):
        authority._box()


async def test_a_stored_root_key_that_is_not_rsa_is_refused(
    sessions: Any, acme_cfg: AcmeSettings
) -> None:
    box = authority._box()
    cert_pem = authority._root_cert(rsa.generate_private_key(65537, 2048)).public_bytes(
        serialization.Encoding.PEM
    )
    ec_pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    async with sessions.begin() as session:
        session.add(
            AzureAuthority(
                id=authority.ROOT_ID, cert_pem=cert_pem.decode(), key_enc=box.encrypt(ec_pem)
            )
        )
    async with sessions.begin() as session:
        with pytest.raises(RuntimeError, match="not an RSA key"):
            await authority._root(session)


async def test_a_certificate_needs_names_and_a_lifetime_in_range(sessions: Any) -> None:
    async with sessions.begin() as session:
        with pytest.raises(ValueError, match="names"):
            await authority.issue_keyed(session, [], 30)
        with pytest.raises(ValueError, match="1 to 397"):
            await authority.issue_keyed(session, ["app.example.test"], 398)
