# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Oracle NoSQL Python SDK (borneo) against a running server of this project.

Run it once, at the end, from the main session, with the server started by scripts/cloud_try.sh:

    ORACLE_CLOUD_URL=http://127.0.0.1:8080 ORACLE_CLOUD_CONFIG=<oci config file> \
    ORACLE_CLOUD_PROFILE=DEFAULT ORACLE_CLOUD_COMPARTMENT=<compartment id> \
        python tests/live/cloud_data_oracle.py

The config file holds the key of a CloudKey made with the Oracle key command, and its public half
is stored on the server. Nothing here calls a real cloud. Each step prints one line and the script
stops at the first step that does not match.
"""

import os

from borneo import (
    DeleteRequest,
    GetRequest,
    ListTablesRequest,
    MultiDeleteRequest,
    NoSQLHandle,
    NoSQLHandleConfig,
    PutRequest,
    QueryRequest,
    TableRequest,
    WriteMultipleRequest,
)
from borneo.common import PutOption
from borneo.iam import SignatureProvider

TABLE = "live_users"


def step(label: str) -> None:
    print(f"ok  {label}")


def main() -> None:
    url = os.environ["ORACLE_CLOUD_URL"]
    provider = SignatureProvider(
        config_file=os.environ["ORACLE_CLOUD_CONFIG"],
        profile_name=os.environ.get("ORACLE_CLOUD_PROFILE", "DEFAULT"),
    )
    config = NoSQLHandleConfig(url)
    config.set_authorization_provider(provider)
    config.set_default_compartment(os.environ["ORACLE_CLOUD_COMPARTMENT"])
    handle = NoSQLHandle(config)
    try:
        handle.do_table_request(
            TableRequest().set_statement(
                f"CREATE TABLE {TABLE} (id INTEGER, name STRING, PRIMARY KEY (SHARD (id), name))"
            ),
            30000,
            1000,
        )
        step("table made")

        names = handle.list_tables(ListTablesRequest()).get_tables()
        assert TABLE in names, names
        step("table listed")

        handle.put(PutRequest().set_table_name(TABLE).set_value({"id": 1, "name": "ann"}))
        got = handle.get(GetRequest().set_table_name(TABLE).set_key({"id": 1, "name": "ann"}))
        assert got.get_value()["name"] == "ann", got.get_value()
        step("row put and read")

        second = handle.put(
            PutRequest()
            .set_table_name(TABLE)
            .set_value({"id": 1, "name": "ann"})
            .set_option(PutOption.IF_ABSENT)
        )
        assert second.get_version() is None
        step("put if absent keeps the first row")

        batch = WriteMultipleRequest()
        batch.add(PutRequest().set_table_name(TABLE).set_value({"id": 2, "name": "cy"}), False)
        batch.add(PutRequest().set_table_name(TABLE).set_value({"id": 3, "name": "di"}), False)
        assert handle.write_multiple(batch).get_success()
        step("write batch")

        # A plain for loop: the result's iterator is read by the loop, not by a comprehension.
        rows = []
        for row in handle.query_iterable(QueryRequest().set_statement(f"SELECT * FROM {TABLE}")):
            rows.append(row)
        assert len(rows) == 3, rows
        step("query reads every row")

        handle.delete(DeleteRequest().set_table_name(TABLE).set_key({"id": 3, "name": "di"}))
        handle.multi_delete(MultiDeleteRequest().set_table_name(TABLE).set_key({"id": 2}))
        step("delete and multi-delete")
    finally:
        handle.do_table_request(
            TableRequest().set_statement(f"DROP TABLE IF EXISTS {TABLE}"), 30000, 1000
        )
        handle.close()
        step("table dropped")


if __name__ == "__main__":
    main()
