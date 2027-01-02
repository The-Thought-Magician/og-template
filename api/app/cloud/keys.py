"""Makes a credential of each cloud, stores what the server needs to check it, and returns what
the owner copies. The secret is shown once; it is not kept, except where the server must read it
back (Amazon and Azure keep it encrypted)."""

import hashlib
import json
import secrets
import uuid
from collections.abc import Mapping
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud.auth import azure_tenant, box, public_key_pem, public_url, server_secret
from app.cloud.mailai import azure_common
from app.config import Settings
from app.models import CloudKey

# Every option of `key add`, by its name in the command (`--ai-user` is `ai_user`).
ALL_OPTIONS = (
    "queues",
    "groups",
    "secrets",
    "monitor",
    "mail",
    "ai",
    "ai_user",
    "id",
    "secret",
    "dynamodb",
    "firestore",
    "bigtable",
    "tables",
    "cosmos",
    "nosql",
    "sql",
    "identity",
    "functions",
    "cloudrun",
    "containers",
    "vms",
    "registry",
    "network",
)
# What each kind of key takes. `key add` refuses an option the kind does not take, so a key never
# gets a limit that no call of its kind reads. The Azure storage account is not here: it has its
# own command path, and takes its queue prefix that way.
KEY_OPTIONS: dict[str, frozenset[str]] = {
    "amazon": frozenset(
        {
            "queues",
            "groups",
            "secrets",
            "monitor",
            "mail",
            "ai",
            "ai_user",
            "id",
            "secret",
            "dynamodb",
            "sql",
            "identity",
            "functions",
            "containers",
            "registry",
            "network",
        }
    ),
    # Each cloud has its own queues option: a queue prefix is never taken from the secrets one.
    "google": frozenset(
        {
            "queues",
            "secrets",
            "monitor",
            "ai",
            "ai_user",
            "firestore",
            "bigtable",
            "sql",
            "identity",
            "functions",
            "cloudrun",
            "vms",
            "registry",
            "network",
        }
    ),
    "azure": frozenset(
        {
            "queues",
            "secrets",
            "monitor",
            "tables",
            "cosmos",
            "sql",
            "functions",
            "containers",
            "vms",
            "registry",
            "network",
        }
    ),
    "azure-mail": frozenset({"mail"}),
    "azure-ai": frozenset({"ai", "ai_user"}),
    "oracle": frozenset(
        {
            "queues",
            "groups",
            "secrets",
            "monitor",
            "mail",
            "ai",
            "ai_user",
            "nosql",
            "sql",
            "identity",
            "functions",
            "containers",
            "vms",
            "registry",
            "network",
        }
    ),
}


def refused_flags(cloud: str, given: Mapping[str, object]) -> list[str]:
    """The flags of the options that were given, and that this kind of key does not take."""
    return [
        "--" + name.replace("_", "-")
        for name, value in given.items()
        if value is not None and name not in KEY_OPTIONS[cloud]
    ]


def _private_pem(private: rsa.RSAPrivateKey) -> str:
    return private.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


async def make_google(
    session: AsyncSession,
    settings: Settings,
    secrets_prefix: str | None,
    monitor: str | None = None,
    *,
    queues: str | None = None,
    firestore: str | None = None,
    bigtable: str | None = None,
    ai_prefix: str | None = None,
    ai_user_id: uuid.UUID | None = None,
    sql_prefix: str | None = None,
    identity: str | None = None,
    functions: str | None = None,
    cloudrun: str | None = None,
    vms: str | None = None,
    registry: str | None = None,
    network: str | None = None,
) -> str:
    """A service account key file whose token address is ours. Returns the file's text. `queues`
    limits the Pub/Sub and Cloud Tasks names; left out, the key may use none. The secrets prefix
    limits only the secrets. `firestore` and `bigtable` are the database and table prefixes.
    `sql_prefix` limits the Cloud SQL instances and Memorystore instances, and `identity` the
    Identity Platform projects, and `network` the API gateways, load balancers and zones."""
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    key_id = secrets.token_hex(20)
    email = f"{key_id[:12]}@local.iam.gserviceaccount.com"
    values: dict[str, object] = {"client_email": email, "project_id": "local"}
    if firestore is not None:
        values["firestore"] = firestore
    if bigtable is not None:
        values["bigtable"] = bigtable
    session.add(
        CloudKey(
            id=key_id,
            cloud="google",
            queue_prefix=queues,
            secret_prefix=secrets_prefix,
            monitor_prefix=monitor,
            ai_prefix=ai_prefix,
            ai_user_id=ai_user_id,
            sql_prefix=sql_prefix,
            identity_prefix=identity,
            function_prefix=functions,
            run_prefix=cloudrun,
            vm_prefix=vms,
            registry_prefix=registry,
            network_prefix=network,
            public_key=public_key_pem(private),
            settings=values,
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


async def make_azure(
    session: AsyncSession,
    settings: Settings,
    secrets_prefix: str | None,
    monitor: str | None = None,
    *,
    queues: str | None = None,
    sql_prefix: str | None = None,
    functions: str | None = None,
    containers: str | None = None,
    vms: str | None = None,
    registry: str | None = None,
    network: str | None = None,
) -> str:
    """The server's tenant, a client id and a client secret, as lines for the environment, and the
    Service Bus connection string of the same key: its name is the client id, its key the secret.
    `queues` limits the Service Bus entities; left out, the key may use none. `sql_prefix` limits
    the Azure SQL servers and caches, and `network` the API management services and gateways."""
    tenant, client = azure_tenant(settings), str(uuid.uuid4())
    client_secret = secrets.token_urlsafe(30)
    session.add(
        CloudKey(
            id=client,
            cloud="azure",
            secret=box(server_secret(settings)).encrypt(client_secret.encode()),
            queue_prefix=queues,
            secret_prefix=secrets_prefix,
            monitor_prefix=monitor,
            sql_prefix=sql_prefix,
            function_prefix=functions,
            container_prefix=containers,
            vm_prefix=vms,
            registry_prefix=registry,
            network_prefix=network,
        )
    )
    return "\n".join(
        [
            f"AZURE_TENANT_ID={tenant}",
            f"AZURE_CLIENT_ID={client}",
            f"AZURE_CLIENT_SECRET={client_secret}",
            f"AZURE_AUTHORITY_HOST={public_url(settings)}",
            f"SERVICEBUS_CONNECTION_STRING={_bus_string(settings, client, client_secret)}",
        ]
    )


def _bus_string(settings: Settings, name: str, secret: str) -> str:
    """The namespace is our host, without a port: a client that needs one sets a custom endpoint,
    as the Service Bus docs say. Our server reads the entity from the audience, not the host."""
    host = urlsplit(public_url(settings)).hostname or "127.0.0.1"
    return f"Endpoint=sb://{host}/;SharedAccessKeyName={name};SharedAccessKey={secret}"


async def make_oracle(
    session: AsyncSession,
    settings: Settings,
    prefix: str | None,
    queues: str | None = None,
    groups: str | None = None,
    monitor: str | None = None,
    *,
    mail_prefix: str | None = None,
    ai_prefix: str | None = None,
    ai_user_id: uuid.UUID | None = None,
    nosql: str | None = None,
    sql_prefix: str | None = None,
    identity: str | None = None,
    functions: str | None = None,
    containers: str | None = None,
    vms: str | None = None,
    registry: str | None = None,
    network: str | None = None,
) -> str:
    """The config values and the private key. Returns the text to copy. `queues` limits the
    queues, topics and subscriptions, and `groups` the consumer groups, as for Amazon. `monitor`
    limits the log groups, namespaces, metrics and alarms. `mail_prefix`, `ai_prefix` and
    `ai_user_id` are the mail sender, the model names and the app user of the mail and AI calls.
    `nosql` limits the NoSQL tables, `sql_prefix` the Autonomous Databases and caches, and
    `identity` the user, group and policy names of the identity calls, and `network` the gateways,
    load balancers, zones and certificates."""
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
            monitor_prefix=monitor,
            queue_prefix=queues,
            group_prefix=groups,
            mail_prefix=mail_prefix,
            ai_prefix=ai_prefix,
            ai_user_id=ai_user_id,
            sql_prefix=sql_prefix,
            identity_prefix=identity,
            function_prefix=functions,
            container_prefix=containers,
            vm_prefix=vms,
            registry_prefix=registry,
            network_prefix=network,
            public_key=public_key_pem(private),
            settings={
                "tenancy": tenancy,
                "user": user,
                "region": settings.cloud_region,
                **({"table_prefix": nosql} if nosql is not None else {}),
            },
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


async def make_azure_text(
    session: AsyncSession,
    settings: Settings,
    kind: str,
    *,
    mail_prefix: str | None = None,
    ai_prefix: str | None = None,
    ai_user_id: uuid.UUID | None = None,
) -> str:
    """A mail key (`azure-mail`) or an AI key (`azure-ai`). Returns its text, shown once. Its id is
    random and is not needed to use the key: the server finds the key by its secret."""
    return await azure_common.make_key(
        session,
        settings,
        kind,
        str(uuid.uuid4()),
        mail_prefix=mail_prefix,
        ai_prefix=ai_prefix,
        ai_user_id=ai_user_id,
    )
