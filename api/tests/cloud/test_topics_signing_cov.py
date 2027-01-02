"""Signing keys: a row that holds a key other than RSA is refused rather than used to sign."""

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from app import config
from app.cloud.auth import box, server_secret
from app.cloud.topics import signing
from app.models import CloudKey

from .test_topics_base import Sessions
from .test_topics_base import sessions as sessions


async def test_a_signing_row_that_holds_an_ec_key_is_refused_and_never_used(
    sessions: Sessions, cloud_settings: config.Settings
) -> None:
    curve = ec.generate_private_key(ec.SECP256R1())
    pem = curve.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    async with sessions.begin() as session:
        session.add(
            CloudKey(
                id=signing._row_id("ec-name"),
                cloud=signing.KIND,
                secret=box(server_secret(cloud_settings)).encrypt(pem),
                public_key="",
                settings={},
            )
        )
    async with sessions.begin() as session:
        with pytest.raises(ValueError, match="not an RSA key"):
            await signing.private_key(session, cloud_settings, "ec-name")
