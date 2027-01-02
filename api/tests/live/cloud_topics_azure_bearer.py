# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure Queue Storage client with a bearer token (Entra), and with a user
delegation SAS, against a running server. It prints each check that passed, and exits 1 if one
failed.

The official client refuses a token credential on a plain http address, so the server is used over
https with its own certificate (scripts/cloud_try.sh keeps the CA file as
`api/.cloud-try/3/tls.crt`). The token address gives out the token for the storage audience.

It is not part of the test run. Set these first, with the values `key add --cloud azure` printed
(scripts/cloud_try.sh keeps them as `api/.cloud-try/3/azure.env`):

    AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET, AZURE_AUTHORITY_HOST
    AZURE_QUEUE_URL          the account's address, for example https://localhost:8232/devacct
    AZURE_CA_FILE            the server's certificate, as a path

Then run:
    uv run -q --no-project --python 3.13 --with azure-identity --with azure-storage-queue \
        python tests/live/cloud_topics_azure_bearer.py
It makes and deletes its own queue, whose name starts with "live-".
"""

import os
import sys
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from azure.identity import ClientSecretCredential
from azure.storage.queue import (
    QueueClient,
    QueueSasPermissions,
    QueueServiceClient,
    generate_queue_sas,
)

FAILED: list[str] = []


def check[T](label: str, action: Callable[[], T]) -> T | None:
    try:
        result = action()
    except Exception as error:
        print(f"FAILED {label}: {error}")
        FAILED.append(label)
        return None
    print(f"passed {label}")
    return result


def refused(label: str, action: Callable[[], Any]) -> None:
    try:
        action()
    except Exception:
        print(f"passed {label}")
        return
    print(f"FAILED {label}: it was accepted")
    FAILED.append(label)


def main() -> int:
    url = os.environ["AZURE_QUEUE_URL"].rstrip("/")
    account = url.rsplit("/", 1)[1]
    verify = os.environ["AZURE_CA_FILE"]
    credential = ClientSecretCredential(
        tenant_id=os.environ["AZURE_TENANT_ID"],
        client_id=os.environ["AZURE_CLIENT_ID"],
        client_secret=os.environ["AZURE_CLIENT_SECRET"],
        authority=os.environ["AZURE_AUTHORITY_HOST"],
        disable_instance_discovery=True,
        connection_verify=verify,
    )
    service = QueueServiceClient(url, credential=credential, connection_verify=verify)
    queue = f"app-live-{uuid.uuid4().hex[:8]}"
    check("bearer create queue", lambda: service.create_queue(queue))
    client = service.get_queue_client(queue)
    check("bearer send a message", lambda: client.send_message("hello-bearer"))
    received = check("bearer receive", lambda: list(client.receive_messages(max_messages=1)))
    if received is not None:
        expect = "hello-bearer"
        print(
            f"passed message text is {expect}"
            if received and received[0].content == expect
            else f"FAILED message text is not {expect}"
        )
        if not received or received[0].content != expect:
            FAILED.append("text")
    now = datetime.now(UTC)
    key = check(
        "user delegation key",
        lambda: service.get_user_delegation_key(start=now, expiry=now + timedelta(hours=1)),
    )
    if key is not None:
        sas = generate_queue_sas(
            account,
            queue,
            user_delegation_key=key,
            permission=QueueSasPermissions(read=True),
            expiry=now + timedelta(minutes=30),
        )
        reader = QueueClient(url, queue, credential=sas, connection_verify=verify)
        check(
            "delegated SAS reads the queue", lambda: list(reader.receive_messages(max_messages=1))
        )
    bad = ClientSecretCredential(
        tenant_id=os.environ["AZURE_TENANT_ID"],
        client_id=os.environ["AZURE_CLIENT_ID"],
        client_secret="not-the-secret",
        authority=os.environ["AZURE_AUTHORITY_HOST"],
        disable_instance_discovery=True,
        connection_verify=verify,
    )
    refused(
        "a wrong client secret gets no token",
        lambda: QueueServiceClient(
            url, credential=bad, connection_verify=verify
        ).get_service_properties(),
    )
    check("delete the queue", lambda: service.delete_queue(queue))
    print("all passed" if not FAILED else f"FAILED: {', '.join(FAILED)}")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
