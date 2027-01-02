# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Azure Storage Queue client (azure-storage-queue 12.18.2) against a running
server. It prints each check that passed, and FAILED lines for the ones that did not.

It is not part of the test run. Start the server with the throwaway script, which makes its
database and keys and prints where they are:

    scripts/cloud_try.sh 3 start

Make the storage account key the same way, from api/, with the same database and CLOUD_SECRET
as the server. scripts/cloud_try.sh exports both only for its own shell, so set them again:

    .venv/bin/python -m app.cloud key add --cloud azure --account devacct --queues app-

Write the two lines it prints, AZURE_STORAGE_ACCOUNT and AZURE_STORAGE_KEY, into
api/.cloud-try/3/azqueue.env. Then run this script:

    AZURE_QUEUE_URL=http://127.0.0.1:<http port>/devacct \
      uv run -q --no-project --python 3.13 --with azure-storage-queue==12.18.2 \
      python tests/live/cloud_topics_azure.py

Stop the server with scripts/cloud_try.sh 3 stop. The script makes and deletes its own queues,
whose names start with "app-live-". The key must have the queue prefix "app-".
"""

import os
import sys
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.queue import (
    QueueClient,
    QueueSasPermissions,
    QueueServiceClient,
    generate_queue_sas,
)

PASSED: list[str] = []
FAILED: list[str] = []


def check(label: str, action: Callable[[], object]) -> None:
    try:
        action()
    except Exception as error:
        FAILED.append(label)
        print(f"FAILED {label}: {type(error).__name__}: {error}")
    else:
        PASSED.append(label)
        print(f"passed {label}")


def main() -> int:
    url = os.environ["AZURE_QUEUE_URL"].rstrip("/")
    account = os.environ["AZURE_STORAGE_ACCOUNT"]
    key = os.environ["AZURE_STORAGE_KEY"]
    conn = (
        f"DefaultEndpointsProtocol=http;AccountName={account};AccountKey={key};QueueEndpoint={url}"
    )
    name = f"app-live-{uuid.uuid4().hex[:8]}"
    service = QueueServiceClient.from_connection_string(conn)
    queue = QueueClient.from_connection_string(conn, name)
    state: dict[str, object] = {}

    def create() -> None:
        queue.create_queue(metadata={"team": "a"})

    def metadata() -> None:
        props = queue.get_queue_properties()
        assert props.metadata.get("team") == "a", props.metadata

    def enqueue() -> None:
        sent = queue.send_message("hello from the live check", visibility_timeout=0)
        state["sent"] = sent.id

    def receive() -> None:
        (got,) = list(queue.receive_messages(max_messages=1, visibility_timeout=60))
        assert got.content == "hello from the live check", got.content
        assert got.dequeue_count == 1, got.dequeue_count
        state["receipt"] = got

    def peek() -> None:
        peeked = queue.peek_messages(max_messages=1)
        assert len(peeked) == 1 and peeked[0].content == "hello from the live check"

    def update() -> None:
        got = state["receipt"]
        updated = queue.update_message(
            got.id, got.pop_receipt, content="changed", visibility_timeout=0
        )
        state["receipt"] = updated

    def stale_receipt() -> None:
        got = state["receipt"]
        try:
            queue.delete_message(got.id, pop_receipt="not-the-receipt")
        except Exception as error:
            assert "PopReceiptMismatch" in str(error) or "400" in str(error), str(error)
            return
        raise AssertionError("a wrong pop receipt was accepted")

    def delete_message() -> None:
        got = state["receipt"]
        queue.delete_message(got.id, pop_receipt=got.pop_receipt)

    def count() -> None:
        props = queue.get_queue_properties()
        assert props.approximate_message_count == 0, props.approximate_message_count

    def listed() -> None:
        names = [
            item.name
            for item in service.list_queues(name_starts_with="app-live-", include_metadata=True)
        ]
        assert name in names, names

    def sas() -> None:
        token = generate_queue_sas(
            account,
            name,
            account_key=key,
            permission=QueueSasPermissions(read=True, add=True, update=True, process=True),
            expiry=datetime.now(UTC) + timedelta(hours=1),
        )
        signed = QueueClient(account_url=f"{url}", queue_name=name, credential=token)
        signed.send_message("signed")
        assert signed.get_queue_properties().approximate_message_count == 1

    def missing() -> None:
        try:
            QueueClient.from_connection_string(conn, f"{name}-missing").get_queue_properties()
        except ResourceNotFoundError:
            return
        raise AssertionError("a missing queue was found")

    def clear() -> None:
        queue.clear_messages()

    def delete_queue() -> None:
        queue.delete_queue()

    steps: list[tuple[str, Callable[[], object]]] = [
        ("create a queue with metadata", create),
        ("read its metadata", metadata),
        ("send a message", enqueue),
        ("receive it with a lease", receive),
        ("peek it without taking it", peek),
        ("update its text and visibility", update),
        ("refuse a wrong pop receipt", stale_receipt),
        ("delete the message", delete_message),
        ("count the messages", count),
        ("list the queues", listed),
        ("use a SAS", sas),
        ("refuse a missing queue", missing),
        ("clear the messages", clear),
        ("delete the queue", delete_queue),
    ]
    for label, action in steps:
        check(label, action)
    print(f"{len(PASSED)} passed, {len(FAILED)} FAILED")
    return 1 if FAILED else 0


if __name__ == "__main__":
    sys.exit(main())
