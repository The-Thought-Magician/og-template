# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure Container Registry management client (azure-mgmt-containerregistry)
against a running server.

It prints each check that passed. It is not part of the test run, and it runs once, at the end of
the list.
The server must have CLOUD_AZURE_REGISTRY=true. Set these first:

    ACR_URL              the server address, for example http://127.0.0.1:8200
    ACR_TOKEN            a bearer token that our server signed for the management audience
    ACR_SUBSCRIPTION     the subscription id the key uses
    ACR_GROUP            a resource group name
    ACR_PREFIX           the registry name prefix of the key, for example app
"""

import os
import sys
import time

from azure.core.credentials import AccessToken
from azure.mgmt.containerregistry import ContainerRegistryManagementClient


class StaticToken:
    """A credential that hands the client the one token the server was given."""

    def get_token(self, *scopes: str, **kwargs: object) -> AccessToken:
        return AccessToken(os.environ["ACR_TOKEN"], int(time.time()) + 3600)


def main() -> int:
    client = ContainerRegistryManagementClient(
        StaticToken(),
        os.environ["ACR_SUBSCRIPTION"],
        base_url=os.environ["ACR_URL"],
        api_version="2026-11-01",
    )
    group, name = os.environ["ACR_GROUP"], f"{os.environ['ACR_PREFIX']}live1"
    available = client.registries.check_name_availability(
        {"name": name, "type": "Microsoft.ContainerRegistry/registries"}
    )
    print(f"check name: {available.name_available}")
    made = client.registries.begin_create(
        group,
        name,
        {"location": "local", "sku": {"name": "Basic"}, "properties": {"adminUserEnabled": True}},
    ).result()
    print(f"create: {made.provisioning_state}")
    print(f"list: {name in [r.name for r in client.registries.list_by_resource_group(group)]}")
    print(
        f"credentials: {len(client.registries.list_credentials(group, name).passwords)} passwords"
    )
    client.registries.begin_delete(group, name).result()
    print("delete: done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
