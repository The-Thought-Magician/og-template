# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Firestore gRPC clients (google-cloud-firestore and
google-cloud-firestore-admin) against a running server, through its gRPC address, with no change
to the client code except the address and the token. Run it once, at the end, by hand: it is not
part of the test run.

Set these before the run, all from the owner's own setup (none is written in this file):
- FIRESTORE_GRPC_ADDRESS, the address of CLOUD_GRPC_PORT, such as 127.0.0.1:50051;
- FIRESTORE_TOKEN, an access token our /google/token gave for a key with a Firestore prefix;
- FIRESTORE_DATABASE, a name under that prefix, such as projects/<project>/databases/(default).

The server must have GOOGLE_DATA_ENABLED=true. It prints one line per step and ends with exit
status 0 when every step matches what the cloud answers. Streams are read to their end.
"""

import os
import sys
import uuid

import grpc
from google.api_core.exceptions import NotFound
from google.cloud.firestore_admin_v1.services.firestore_admin import FirestoreAdminClient
from google.cloud.firestore_admin_v1.services.firestore_admin.transports import (
    FirestoreAdminGrpcTransport,
)
from google.cloud.firestore_v1.services.firestore import FirestoreClient
from google.cloud.firestore_v1.services.firestore.transports import FirestoreGrpcTransport


def _step(name: str, ok: bool) -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        sys.exit(1)


def main() -> None:
    address = os.environ["FIRESTORE_GRPC_ADDRESS"]
    token = os.environ["FIRESTORE_TOKEN"]
    database = os.environ["FIRESTORE_DATABASE"]
    metadata = [("authorization", f"Bearer {token}")]
    channel = grpc.insecure_channel(address)
    client = FirestoreClient(transport=FirestoreGrpcTransport(channel=channel))
    admin = FirestoreAdminClient(transport=FirestoreAdminGrpcTransport(channel=channel))
    collection = f"{database}/documents/live-{uuid.uuid4().hex[:8]}"
    name = f"{collection}/one"

    try:
        client.get_document(request={"name": name}, metadata=metadata)
        _step("a missing document is NOT_FOUND", False)
    except NotFound:
        _step("a missing document is NOT_FOUND", True)

    write = {"update": {"name": name, "fields": {"n": {"integer_value": 7}}}}
    client.commit(request={"database": database, "writes": [write]}, metadata=metadata)
    got = client.get_document(request={"name": name}, metadata=metadata)
    _step("a committed document is read back", got.fields["n"].integer_value == 7)

    batch = client.batch_get_documents(
        request={"database": database, "documents": [name]}, metadata=metadata
    )
    _step("batch get streams the document", any(item.found.name == name for item in batch))

    query = {
        "parent": database + "/documents",
        "structured_query": {"from": [{"collection_id": collection.rsplit("/", 1)[1]}]},
    }
    rows = list(client.run_query(request=query, metadata=metadata))
    _step("a query streams the document", any(row.document.name == name for row in rows))

    aggregate = {
        "parent": database + "/documents",
        "structured_aggregation_query": {
            "structured_query": {"from": [{"collection_id": collection.rsplit("/", 1)[1]}]},
            "aggregations": [{"alias": "c", "count": {}}],
        },
    }
    counts = list(client.run_aggregation_query(request=aggregate, metadata=metadata))
    _step("a count streams one row", len(counts) >= 1)

    client.delete_document(request={"name": name}, metadata=metadata)
    try:
        client.get_document(request={"name": name}, metadata=metadata)
        _step("a deleted document is NOT_FOUND", False)
    except NotFound:
        _step("a deleted document is NOT_FOUND", True)

    databases = admin.list_databases(
        request={"parent": database.rsplit("/databases", 1)[0]}, metadata=metadata
    )
    _step("admin lists the databases", databases is not None)
    channel.close()


if __name__ == "__main__":
    main()
