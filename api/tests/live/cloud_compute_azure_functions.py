# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Azure management client (azure-mgmt-web) against a running server.

It prints each check that passed.

It is not part of the test run. Set these first:

    AZURE_FUNCTIONS_URL        the server address, for example http://127.0.0.1:8300
    AZURE_FUNCTIONS_TOKEN      a bearer token the server signed for the management audience
    AZURE_SUBSCRIPTION_ID      the subscription id that the key's function prefix allows
    AZURE_FUNCTIONS_GROUP      a resource group name, for example rg-one
    AZURE_FUNCTIONS_APP        a function app name that starts with the key's prefix

Then run it by hand, once, at the end of the work. It makes no call to Azure itself.
"""

import os
import time

from azure.core.credentials import AccessToken
from azure.mgmt.web import WebSiteManagementClient


class StaticToken:
    """Hands the server's token to the client. The token is never printed."""

    def __init__(self, token: str) -> None:
        self.token = token

    def get_token(self, *scopes: str, **kwargs: object) -> AccessToken:
        return AccessToken(self.token, int(time.time()) + 3600)


def check(name: str) -> None:
    print(f"ok  {name}")


def main() -> None:
    url = os.environ["AZURE_FUNCTIONS_URL"]
    sub = os.environ["AZURE_SUBSCRIPTION_ID"]
    group = os.environ["AZURE_FUNCTIONS_GROUP"]
    app = os.environ["AZURE_FUNCTIONS_APP"]
    client = WebSiteManagementClient(
        StaticToken(os.environ["AZURE_FUNCTIONS_TOKEN"]),
        sub,
        base_url=url,
        credential_scopes=["https://management.azure.com/.default"],
    )
    sites = client.web_apps

    site = sites.begin_create_or_update(
        group,
        app,
        {"location": "westus", "kind": "functionapp", "properties": {"httpsOnly": True}},
    ).result()
    assert site.name == app
    check("create the function app")

    assert sites.get(group, app).name == app
    check("get the function app")

    names = [item.name for item in sites.list_by_resource_group(group)]
    assert app in names
    check("list the function apps of the group")

    sites.stop(group, app)
    sites.start(group, app)
    sites.restart(group, app)
    check("stop, start and restart")

    fn = sites.begin_create_function(
        group, app, "fn-one", {"properties": {"language": "python", "config": {}}}
    ).result()
    assert fn.name.endswith("fn-one")
    check("create a function")

    keys = sites.list_function_keys(group, app, "fn-one")
    assert "default" in keys.properties
    check("list the keys of a function")

    host = sites.list_host_keys(group, app)
    assert host.master_key
    check("list the host keys")

    assert sites.list_application_settings(group, app).properties is not None
    check("list the app settings")

    sites.delete_function(group, app, "fn-one")
    sites.delete(group, app)
    check("delete the function and the app")


if __name__ == "__main__":
    main()
