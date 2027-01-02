# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Live check of the Azure data services on our server, with Microsoft's own Python clients.

Start the server with scripts/cloud_try.sh, then set CLOUD_URL (for example http://127.0.0.1:8200),
CLOUD_TABLE_ACCOUNT with its key in CLOUD_TABLE_KEY, and CLOUD_COSMOS_KEY for a Cosmos account.
A Cosmos account is the first label of its address, so CLOUD_COSMOS_URL is for example
http://cosacct.localhost:8200 for the account cosacct.
The script calls only the address it is given, never Azure itself.
"""

import os
import socket
import uuid

from azure.core.credentials import AzureNamedKeyCredential
from azure.cosmos import CosmosClient, PartitionKey
from azure.data.tables import TableServiceClient

_look_up = socket.getaddrinfo


def _local(
    host: str,
    port: int | str | None,
    family: int = 0,
    type: int = 0,
    proto: int = 0,
    flags: int = 0,
) -> object:
    """Names under .localhost are this machine, which not every Python can look up."""
    name = "127.0.0.1" if str(host).endswith(".localhost") else host
    return _look_up(name, port, family, type, proto, flags)


socket.getaddrinfo = _local


def check_tables(url: str) -> None:
    account = os.environ["CLOUD_TABLE_ACCOUNT"]
    service = TableServiceClient(
        endpoint=f"{url}/{account}",
        credential=AzureNamedKeyCredential(account, os.environ["CLOUD_TABLE_KEY"]),
    )
    name = "t" + uuid.uuid4().hex[:8]
    table = service.create_table(name)
    table.create_entity({"PartitionKey": "p", "RowKey": "1", "Name": "Ann", "Count": 3})
    assert table.get_entity("p", "1")["Name"] == "Ann"
    table.upsert_entity({"PartitionKey": "p", "RowKey": "1", "Count": 4}, mode="merge")
    assert len(list(table.query_entities("Count eq 4"))) == 1
    table.submit_transaction(
        [
            ("create", {"PartitionKey": "p", "RowKey": "2"}),
            ("create", {"PartitionKey": "p", "RowKey": "3"}),
        ]
    )
    service.delete_table(name)


def check_cosmos(url: str) -> None:
    client = CosmosClient(
        url, {"masterKey": os.environ["CLOUD_COSMOS_KEY"]}, connection_verify=False
    )
    database = client.create_database("db" + uuid.uuid4().hex[:8])
    container = database.create_container(id="c", partition_key=PartitionKey(path="/pk"))
    container.create_item({"id": "1", "pk": "a", "n": 2})
    counted = list(
        container.query_items("SELECT VALUE COUNT(1) FROM c", enable_cross_partition_query=True)
    )
    assert counted == [1]
    client.delete_database(database.id)


if __name__ == "__main__":
    base = os.environ["CLOUD_URL"]
    check_tables(base)
    check_cosmos(os.environ["CLOUD_COSMOS_URL"])
    print("live check of the Azure data services passed")
