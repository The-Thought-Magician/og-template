# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Bigtable gRPC clients (google-cloud-bigtable, its data client and its table
admin client) against a running server, through its gRPC address, with no change to the client
code except the address and the token. Run it once, at the end, by hand: it is not part of the
test run.

Set these before the run, all from the owner's own setup (none is written in this file):
- BIGTABLE_GRPC_ADDRESS, the address of CLOUD_GRPC_PORT, such as 127.0.0.1:50051;
- BIGTABLE_TOKEN, an access token our /google/token gave for a key with a Bigtable prefix;
- BIGTABLE_INSTANCE, a name under that prefix, such as projects/<project>/instances/<instance>.

The server must have GOOGLE_DATA_ENABLED=true. It prints one line per step and ends with exit
status 0 when every step matches what the cloud answers. Streams are read to their end.
"""

import os
import sys
import uuid

import grpc
from google.api_core.exceptions import NotFound
from google.cloud.bigtable_admin_v2 import BigtableInstanceAdminClient, BigtableTableAdminClient
from google.cloud.bigtable_admin_v2.services.bigtable_instance_admin.transports import (
    BigtableInstanceAdminGrpcTransport,
)
from google.cloud.bigtable_admin_v2.services.bigtable_table_admin.transports import (
    BigtableTableAdminGrpcTransport,
)
from google.cloud.bigtable_v2.services.bigtable import BigtableClient
from google.cloud.bigtable_v2.services.bigtable.transports import BigtableGrpcTransport


def _step(name: str, ok: bool) -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {name}")
    if not ok:
        sys.exit(1)


def main() -> None:
    address = os.environ["BIGTABLE_GRPC_ADDRESS"]
    token = os.environ["BIGTABLE_TOKEN"]
    instance = os.environ["BIGTABLE_INSTANCE"]
    metadata = [("authorization", f"Bearer {token}")]
    channel = grpc.insecure_channel(address)
    data = BigtableClient(transport=BigtableGrpcTransport(channel=channel))
    admin = BigtableTableAdminClient(transport=BigtableTableAdminGrpcTransport(channel=channel))
    table_id = f"live-{uuid.uuid4().hex[:8]}"
    table = f"{instance}/tables/{table_id}"
    # The instance is made here when it is not there yet, as the cloud needs it first.
    instances = BigtableInstanceAdminClient(
        transport=BigtableInstanceAdminGrpcTransport(channel=channel)
    )
    try:
        instances.get_instance(request={"name": instance}, metadata=metadata)
    except NotFound:
        project, instance_id = instance.split("/")[1], instance.split("/")[3]
        instances.create_instance(
            request={
                "parent": f"projects/{project}",
                "instance_id": instance_id,
                "instance": {"display_name": instance_id, "type_": "PRODUCTION"},
                "clusters": {
                    "live-c1": {
                        "location": f"projects/{project}/locations/us-east1-b",
                        "serve_nodes": 1,
                    }
                },
            },
            metadata=metadata,
        ).result(timeout=60)

    admin.create_table(
        request={
            "parent": instance,
            "table_id": table_id,
            "table": {"column_families": {"cf": {}}},
        },
        metadata=metadata,
    )
    _step("the table is created", True)

    data.mutate_row(
        request={
            "table_name": table,
            "row_key": b"row-1",
            "mutations": [
                {
                    "set_cell": {
                        "family_name": "cf",
                        "column_qualifier": b"q",
                        "value": b"v1",
                    }
                }
            ],
        },
        metadata=metadata,
    )
    _step("one cell is written", True)

    rows = list(data.read_rows(request={"table_name": table}, metadata=metadata))
    cells = [chunk for answer in rows for chunk in answer.chunks]
    _step(
        "the row is read back in chunks with its value",
        any(
            chunk.row_key == b"row-1" and chunk.value == b"v1" and chunk.commit_row
            for chunk in cells
        ),
    )

    keys = list(data.sample_row_keys(request={"table_name": table}, metadata=metadata))
    # An empty last key marks the end of the table, but only when it is present (the docs say so).
    sampled = [key.row_key for key in keys]
    in_order = bool(sampled) and sampled == sorted(sampled)
    _step("the sampled keys are not empty and come in order", in_order)

    results = list(
        data.mutate_rows(
            request={
                "table_name": table,
                "entries": [
                    {
                        "row_key": b"row-2",
                        "mutations": [
                            {
                                "set_cell": {
                                    "family_name": "cf",
                                    "column_qualifier": b"q",
                                    "value": b"v2",
                                },
                            }
                        ],
                    }
                ],
            },
            metadata=metadata,
        )
    )
    _step(
        "a batch of rows is written with an OK status",
        all(entry.status.code == 0 for answer in results for entry in answer.entries),
    )

    admin.delete_table(request={"name": table}, metadata=metadata)
    _step("the table is deleted", True)
    channel.close()


if __name__ == "__main__":
    main()
