# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure Key Vault secrets client against a running server.

It prints each check that passed.

It is not part of the test run. Set these first, with the values `key add --cloud azure` printed:

    AZURE_VAULT_URL       the server address, for example https://127.0.0.1:8200
    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET
    AZURE_AUTHORITY_HOST  the server address again, used as the login address
    AZURE_CA_FILE         optional: a CA file, when the server uses a self-signed certificate

Then run:
    uv run --with azure-keyvault-secrets --with azure-identity \
        python tests/live/cloud_secrets_azure.py
It makes and deletes its own secrets, whose names start with "live-".
"""

import os
import sys
import uuid
from collections.abc import Callable
from typing import Any

from azure.identity import ClientSecretCredential
from azure.keyvault.secrets import SecretClient

PASSED: list[str] = []


def check(label: str, action: Callable[[], Any]) -> None:
    try:
        action()
    except Exception as error:
        print(f"FAILED {label}: {type(error).__name__}: {error}")
        sys.exit(1)
    PASSED.append(label)
    print(f"passed {label}")


def main() -> None:
    vault = os.environ["AZURE_VAULT_URL"].rstrip("/")
    authority = os.environ["AZURE_AUTHORITY_HOST"].rstrip("/")
    options: dict[str, Any] = {"authority": authority, "disable_instance_discovery": True}
    if ca := os.environ.get("AZURE_CA_FILE"):
        options["connection_verify"] = ca
    credential = ClientSecretCredential(
        os.environ["AZURE_TENANT_ID"],
        os.environ["AZURE_CLIENT_ID"],
        os.environ["AZURE_CLIENT_SECRET"],
        **options,
    )
    client_options: dict[str, Any] = {"verify_challenge_resource": False}
    if ca:
        client_options["connection_verify"] = ca
    client = SecretClient(vault, credential, **client_options)
    name = f"live-{uuid.uuid4().hex[:12]}"

    state: dict[str, Any] = {}

    def make() -> None:
        state["first"] = client.set_secret(name, "one", tags={"team": "ops"})
        state["second"] = client.set_secret(name, "two", content_type="text/plain")
        assert state["second"].value == "two"

    def read() -> None:
        assert client.get_secret(name).value == "two"
        first = state["first"]
        assert client.get_secret(name, first.properties.version).value == "one"

    def update() -> None:
        updated = client.update_secret_properties(name, tags={"team": "dev"}, enabled=True)
        assert updated.tags == {"team": "dev"}

    def listed() -> None:
        names = [item.name for item in client.list_properties_of_secrets() if item.name == name]
        assert names == [name]

    def versions() -> None:
        found = list(client.list_properties_of_secret_versions(name))
        assert len(found) == 2, found

    def backup() -> None:
        state["blob"] = client.backup_secret(name)

    def delete() -> None:
        poller = client.begin_delete_secret(name)
        state["deleted"] = poller.result()
        assert state["deleted"].name == name

    def read_deleted() -> None:
        assert client.get_deleted_secret(name).name == name
        assert name in [item.name for item in client.list_deleted_secrets()]

    def recover() -> None:
        recovered = client.begin_recover_deleted_secret(name).result()
        assert recovered.name == name
        assert client.get_secret(name).value == "two"

    def restore() -> None:
        client.begin_delete_secret(name).result()
        client.purge_deleted_secret(name)
        client.restore_secret_backup(state["blob"])
        assert client.get_secret(name).value == "two"

    def cleanup() -> None:
        client.begin_delete_secret(name).result()
        client.purge_deleted_secret(name)

    steps = [
        ("set_secret", make),
        ("get_secret", read),
        ("update_secret_properties", update),
        ("list_properties_of_secrets", listed),
        ("list_properties_of_secret_versions", versions),
        ("backup_secret", backup),
        ("begin_delete_secret", delete),
        ("get_deleted_secret and list_deleted_secrets", read_deleted),
        ("begin_recover_deleted_secret", recover),
        ("restore_secret_backup (after purge)", restore),
        ("delete_secret and purge_deleted_secret", cleanup),
    ]
    for label, action in steps:
        check(label, action)
    print(f"all {len(PASSED)} checks passed")


if __name__ == "__main__":
    main()
