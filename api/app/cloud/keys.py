"""Makes a credential of each cloud, stores what the server needs to check it, and returns what
the owner copies. The secret is shown once; it is not kept, except where the server must read it
back (Amazon and Azure keep it encrypted)."""

import hashlib
import json
import secrets
import uuid

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import box, public_key_pem, public_url, server_secret
from app.config import Settings
from app.models import CloudKey


def _private_pem(private: rsa.RSAPrivateKey) -> str:
    return private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


async def make_google(session: AsyncSession, settings: Settings, prefix: str | None) -> str:
    """A service account key file whose token address is ours. Returns the file's text."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_id = secrets.token_hex(20)
    email = f"{key_id[:12]}@local.iam.gserviceaccount.com"
    session.add(
        CloudKey(
            id=key_id,
            cloud="google",
            secret_prefix=prefix,
            public_key=public_key_pem(private),
            settings={"client_email": email, "project_id": "local"},
        )
    )
    file = {
        "type": "service_account",
        "project_id": "local",
        "private_key_id": key_id,
        "private_key": _private_pem(private),
        "client_email": email,
        "token_uri": f"{public_url(settings)}/google/token",
        "universe_domain": "googleapis.com",
    }
    return json.dumps(file, indent=2)


async def make_azure(session: AsyncSession, settings: Settings, prefix: str | None) -> str:
    """A tenant, a client id and a client secret. Returns the lines for the environment."""
    tenant, client = str(uuid.uuid4()), str(uuid.uuid4())
    client_secret = secrets.token_urlsafe(30)
    session.add(
        CloudKey(
            id=client,
            cloud="azure",
            secret=box(server_secret(settings)).encrypt(client_secret.encode()),
            secret_prefix=prefix,
            settings={"tenant_id": tenant},
        )
    )
    return "\n".join(
        [
            f"AZURE_TENANT_ID={tenant}",
            f"AZURE_CLIENT_ID={client}",
            f"AZURE_CLIENT_SECRET={client_secret}",
            f"AZURE_AUTHORITY_HOST={public_url(settings)}",
        ]
    )


async def make_oracle(session: AsyncSession, settings: Settings, prefix: str | None) -> str:
    """The config values and the private key. Returns the text to copy."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    der = private.public_key().public_bytes(
        serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    digest = hashlib.md5(der, usedforsecurity=False).digest()
    fingerprint = ":".join(f"{byte:02x}" for byte in digest)
    tenancy = f"ocid1.tenancy.oc1..{secrets.token_hex(16)}"
    user = f"ocid1.user.oc1..{secrets.token_hex(16)}"
    session.add(
        CloudKey(
            id=f"{tenancy}/{user}/{fingerprint}",
            cloud="oracle",
            secret_prefix=prefix,
            public_key=public_key_pem(private),
            settings={"tenancy": tenancy, "user": user, "region": settings.cloud_region},
        )
    )
    config = "\n".join(
        [
            "[DEFAULT]",
            f"user={user}",
            f"fingerprint={fingerprint}",
            f"tenancy={tenancy}",
            f"region={settings.cloud_region}",
            f"endpoint={public_url(settings)}",
        ]
    )
    return f"{config}\n\n{_private_pem(private)}"
