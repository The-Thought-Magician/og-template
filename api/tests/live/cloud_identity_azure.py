# The cloud's client is not in the project, so its imports are not checked.
# pyright: reportMissingImports=false, reportMissingModuleSource=false
"""Runs the official Microsoft Graph client (msgraph-sdk, with azure-identity) against a running
server.

It prints each check that passed. It is not part of the test run. Set these first:

    IDENTITY_AZURE_URL            the server address, for example https://127.0.0.1:8200
    IDENTITY_AZURE_TENANT         the tenant the server gave out (its Entra configuration address)
    IDENTITY_AZURE_CLIENT_ID      the appId of an application made on the server
    IDENTITY_AZURE_CLIENT_SECRET  a client secret of that application, as addPassword returned it

Bearer tokens are refused over plain http by the client, so the server must run over https.
The client's authority and base-address settings are not confirmed from its source; see the spec.
The calls used here follow the Graph docs of users, groups, members and delta (see the spec).
"""

import asyncio
import os

from azure.identity.aio import ClientSecretCredential
from msgraph import GraphServiceClient
from msgraph.generated.applications.item.add_password.add_password_post_request_body import (
    AddPasswordPostRequestBody,
)
from msgraph.generated.models.application import Application
from msgraph.generated.models.group import Group
from msgraph.generated.models.password_credential import PasswordCredential
from msgraph.generated.models.password_profile import PasswordProfile
from msgraph.generated.models.reference_create import ReferenceCreate
from msgraph.generated.models.user import User

GRAPH_SCOPE = ["https://graph.microsoft.com/.default"]


def _env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value:
        raise SystemExit(f"Set {name} first; see the docstring of this file.")
    return value


async def check_applications(client: GraphServiceClient) -> None:
    apps = await client.applications.get()
    print("list applications: ok", len(apps.value or []))
    made = await client.applications.post(Application(display_name="Live check"))
    print("create application: ok", made.id is not None)
    apps_item = client.applications.by_application_id(made.id)
    secret = await apps_item.add_password.post(
        body=AddPasswordPostRequestBody(password_credential=PasswordCredential(display_name="live"))
    )
    print("add password: ok", bool(secret.secret_text))
    await apps_item.delete()
    print("delete application: ok")


async def check_users_and_groups(client: GraphServiceClient) -> None:
    user = await client.users.post(
        User(
            account_enabled=True,
            display_name="Live Check",
            mail_nickname="livecheck",
            user_principal_name="livecheck@example.com",
            password_profile=PasswordProfile(
                password="a live check password", force_change_password_next_sign_in=True
            ),
        )
    )
    print("create user: ok", user.id is not None)
    listed = await client.users.get()
    print("list users: ok", len(listed.value or []))
    delta = await client.users.delta.get()
    print("users delta: ok", bool(delta.odata_delta_link or delta.odata_next_link))
    group = await client.groups.post(
        Group(
            display_name="Live group",
            mail_nickname="livegroup",
            security_enabled=True,
            mail_enabled=False,
        )
    )
    print("create group: ok", group.id is not None)
    await client.groups.by_group_id(group.id).members.ref.post(
        ReferenceCreate(odata_id=f"https://graph.microsoft.com/v1.0/directoryObjects/{user.id}")
    )
    print("add member: ok")
    members = await client.groups.by_group_id(group.id).members.get()
    print("list members: ok", len(members.value or []))
    await client.users.by_user_id(user.id).delete()
    await client.groups.by_group_id(group.id).delete()
    print("delete user and group: ok")


async def main() -> None:
    base = _env("IDENTITY_AZURE_URL").rstrip("/")
    # Our address is not a Microsoft one; a self-signed certificate is trusted from its CA file.
    ca = os.environ.get("IDENTITY_AZURE_CA_FILE", "")
    if ca:
        os.environ["SSL_CERT_FILE"] = ca
    credential = ClientSecretCredential(
        tenant_id=_env("IDENTITY_AZURE_TENANT"),
        client_id=_env("IDENTITY_AZURE_CLIENT_ID"),
        client_secret=_env("IDENTITY_AZURE_CLIENT_SECRET"),
        authority=base,
        disable_instance_discovery=True,
        connection_verify=ca or True,
    )
    token = await credential.get_token(*GRAPH_SCOPE)
    print("token: ok", bool(token.token))
    client = GraphServiceClient(credentials=credential, scopes=GRAPH_SCOPE)
    client.request_adapter.base_url = f"{base}/v1.0"
    await check_applications(client)
    await check_users_and_groups(client)
    await credential.close()


if __name__ == "__main__":
    asyncio.run(main())
