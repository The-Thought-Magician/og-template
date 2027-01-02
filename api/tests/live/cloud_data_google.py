# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
# The SDK is not installed here, so its objects have no type.
# pyright: reportAttributeAccessIssue=false, reportIndexIssue=false
"""Runs the official Firestore and Bigtable Python clients against a running server.

Set DATA_HOST (host:port of our gRPC server, with TLS), DATA_TOKEN (a bearer token our server
signed in for this test) and DATA_PROJECT. The test makes its own document and its own table,
and removes them at the end. The server must have GOOGLE_DATA_ENABLED=true.

Not confirmed here: how the Bigtable client takes a TLS endpoint from `client_options`; the first
run shows it, and the docs record what happened.
"""

import os
import threading
import uuid
from collections.abc import Iterable

from google.cloud import bigtable, firestore
from google.cloud.bigtable import column_family
from google.cloud.firestore_v1.pipeline_expressions import Field
from google.oauth2.credentials import Credentials


def _settings() -> tuple[str, str, Credentials]:
    host = os.environ["DATA_HOST"]
    project = os.environ.get("DATA_PROJECT", "live-test")
    creds = Credentials(os.environ["DATA_TOKEN"])
    return host, project, creds


def firestore_round_trip(host: str, project: str, creds: Credentials) -> None:
    db = firestore.Client(
        project=project,
        credentials=creds,
        client_options={"api_endpoint": host},
        database="(default)",
    )
    ref = db.collection("live-test").document(uuid.uuid4().hex)
    ref.set({"n": 1, "tags": ["a"]})
    assert ref.get().to_dict()["n"] == 1
    found = list(db.collection("live-test").where("n", "==", 1).stream())
    assert any(item.id == ref.id for item in found)
    batch = db.batch()
    batch.update(ref, {"n": 2})
    batch.commit()
    assert ref.get().to_dict()["n"] == 2
    ref.delete()
    assert not ref.get().exists


def firestore_listen_and_pipeline(host: str, project: str, creds: Credentials) -> None:
    """A watch on one document (Listen, over gRPC) and a pipeline over a collection.

    Not confirmed here: the pipeline entry point of the client (`db.pipeline()`); the first run
    shows whether it is the one the client has, and the docs record it."""
    db = firestore.Client(
        project=project,
        credentials=creds,
        client_options={"api_endpoint": host},
        database="(default)",
    )
    ref = db.collection("live-test").document(uuid.uuid4().hex)
    ref.set({"n": 1})
    seen: list[int] = []
    moved = threading.Event()

    def on_change(docs: Iterable[object], changes: object, read_time: object) -> None:
        for doc in docs:
            if doc.id == ref.id:
                seen.append(doc.to_dict()["n"])
                moved.set()

    watch = ref.on_snapshot(on_change)
    try:
        assert moved.wait(30), "no snapshot from Listen within 30 seconds"
        moved.clear()
        ref.update({"n": 2})
        assert moved.wait(30), "no change from Listen within 30 seconds"
        assert seen[-1] == 2
    finally:
        watch.unsubscribe()
    found = db.pipeline().collection("live-test").where(Field.of("n").equal(2)).execute()
    assert any(result.ref and result.ref.id == ref.id for result in found)
    ref.delete()


def firestore_backup_schedule(host: str, project: str, creds: Credentials) -> None:
    """A daily backup schedule through the official admin client, read back and removed. The
    server must have FIRESTORE_BACKUPS_ENABLED=true. The copies are made at 00:00 UTC, so this
    run checks the schedule, not a copy.

    Not confirmed here: that the admin client takes the same TLS endpoint as the data client."""
    from google.cloud import firestore_admin_v1
    from google.protobuf import duration_pb2

    admin = firestore_admin_v1.FirestoreAdminClient(
        credentials=creds, client_options={"api_endpoint": host}
    )
    database = f"projects/{project}/databases/(default)"
    made = admin.create_backup_schedule(
        parent=database,
        backup_schedule=firestore_admin_v1.types.BackupSchedule(
            retention=duration_pb2.Duration(seconds=604800),
            daily_recurrence=firestore_admin_v1.types.DailyRecurrence(),
        ),
    )
    try:
        assert made.name.startswith(f"{database}/backupSchedules/")
        listed = admin.list_backup_schedules(parent=database).backup_schedules
        assert any(item.name == made.name for item in listed)
    finally:
        admin.delete_backup_schedule(name=made.name)


def bigtable_instance(host: str, project: str, creds: Credentials) -> None:
    """The instance the Bigtable steps use: made here when it is not there yet."""
    from google.cloud import bigtable
    from google.cloud.bigtable import enums

    client = bigtable.Client(
        project=project,
        admin=True,
        credentials=creds,
        client_options={"api_endpoint": host},
    )
    instance = client.instance(
        "live-test-instance",
        display_name="live-test-instance",
        instance_type=enums.Instance.Type.PRODUCTION,
    )
    if not instance.exists():
        cluster = instance.cluster("live-c1", location_id="us-east1-b", serve_nodes=1)
        instance.create(clusters=[cluster]).result(timeout=120)


def bigtable_round_trip(host: str, project: str, creds: Credentials) -> None:
    client = bigtable.Client(
        project=project,
        admin=True,
        credentials=creds,
        client_options={"api_endpoint": host},
    )
    instance = client.instance("live-test-instance")
    table = instance.table(f"live_{uuid.uuid4().hex[:8]}")
    table.create(column_families={"f": column_family.MaxVersionsGCRule(2)})
    try:
        row = table.direct_row(b"row-1")
        row.set_cell("f", b"q", b"value")
        row.commit()
        found = table.read_row(b"row-1")
        assert found.cells["f"][b"q"][0].value == b"value"
    finally:
        table.delete()


def bigtable_aggregate_sql_view(host: str, project: str, creds: Credentials) -> None:
    """An aggregate family, AddToCell through the data client, a SQL read, and a logical view over
    it.

    The admin client makes the family (the high-level client has no aggregate type); the data client
    adds to the cell; ExecuteQuery reads it back, and a logical view reads the same rows by name.
    """
    from google.cloud.bigtable.data import AddToCell, BigtableDataClient
    from google.cloud.bigtable.data.execute_query import SqlType
    from google.cloud.bigtable_admin_v2 import BigtableInstanceAdminClient, BigtableTableAdminClient
    from google.cloud.bigtable_admin_v2 import types as admin

    options = {"api_endpoint": host}
    parent = f"projects/{project}/instances/live-test-instance"
    int64 = admin.Type(
        int64_type=admin.Type.Int64(
            encoding=admin.Type.Int64.Encoding(
                big_endian_bytes=admin.Type.Int64.Encoding.BigEndianBytes()
            )
        )
    )
    value_type = admin.Type(
        aggregate_type=admin.Type.Aggregate(input_type=int64, sum=admin.Type.Aggregate.Sum())
    )
    # A deleted table keeps its ID for 7 days, so each run uses a new one.
    table_id = f"live_agg_{uuid.uuid4().hex[:8]}"
    tables = BigtableTableAdminClient(credentials=creds, client_options=options)
    tables.create_table(
        request={
            "parent": parent,
            "table_id": table_id,
            "table": {"column_families": {"s": {"value_type": value_type}}},
        }
    )
    try:
        data = BigtableDataClient(project=project, credentials=creds, client_options=options)
        table = data.get_table("live-test-instance", table_id)
        table.mutate_row(b"row-1", AddToCell("s", b"q", 5, 0))
        table.mutate_row(b"row-1", AddToCell("s", b"q", 7, 0))
        result = data.execute_query(
            f"SELECT _key, s['q'] AS total FROM {table_id} WHERE _key = @k",
            "live-test-instance",
            parameters={"k": b"row-1"},
            parameter_types={"k": SqlType.Bytes()},
        )
        rows = list(result)
        assert (rows[0]["_key"], rows[0]["total"]) == (b"row-1", 12)
        admin_client = BigtableInstanceAdminClient(credentials=creds, client_options=options)
        view_id = f"live_view_{uuid.uuid4().hex[:8]}"
        query = f"SELECT _key AS k, s['q'] AS total FROM {table_id}"
        admin_client.create_logical_view(
            parent=parent, logical_view={"query": query}, logical_view_id=view_id
        ).result(timeout=60)
        seen = list(data.execute_query(f"SELECT k, total FROM {view_id}", "live-test-instance"))
        assert [(row["k"], row["total"]) for row in seen] == [(b"row-1", 12)]
        admin_client.delete_logical_view(name=f"{parent}/logicalViews/{view_id}")
    finally:
        tables.delete_table(name=f"{parent}/tables/{table_id}")


if __name__ == "__main__":
    host, project, creds = _settings()
    firestore_round_trip(host, project, creds)
    firestore_listen_and_pipeline(host, project, creds)
    firestore_backup_schedule(host, project, creds)
    bigtable_instance(host, project, creds)
    bigtable_round_trip(host, project, creds)
    bigtable_aggregate_sql_view(host, project, creds)
    print("data live: ok")
