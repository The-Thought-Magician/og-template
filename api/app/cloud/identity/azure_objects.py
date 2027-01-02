"""The three Graph collections of the directory (users, groups, service principals) as Graph writes
them.

Each collection names the fields a `$filter`, `$select` and `$orderby` may use, and the column
behind
each one. The JSON of a row never carries a password, and a field this server does not keep is left
out rather than sent as null.
"""

from typing import Any

from app.cloud.identity import azure_odata as odata
from app.cloud.identity.azure_lists import Collection
from app.cloud.identity.tables_azure import EntraGroup, EntraServicePrincipal, EntraUser

MEMBER_KINDS = ("user", "group", "servicePrincipal")  # the kinds a membership row may hold


def user_json(row: EntraUser) -> dict[str, Any]:
    return {
        "@odata.type": "#microsoft.graph.user",
        "id": row.id,
        "displayName": row.display_name,
        "mailNickname": row.mail_nickname,
        "userPrincipalName": row.user_principal_name,
        "accountEnabled": row.account_enabled,
        "createdDateTime": odata.stamp(row.created_at),
        "passwordPolicies": row.password_policies,
    }


def group_json(row: EntraGroup) -> dict[str, Any]:
    return {
        "@odata.type": "#microsoft.graph.group",
        "id": row.id,
        "displayName": row.display_name,
        "description": row.description,
        "mailNickname": row.mail_nickname,
        "mail": None,  # this server does not send group mail
        "mailEnabled": row.mail_enabled,
        "securityEnabled": row.security_enabled,
        "groupTypes": list(row.group_types),
        "createdDateTime": odata.stamp(row.created_at),
    }


def sp_json(row: EntraServicePrincipal) -> dict[str, Any]:
    return {
        "@odata.type": "#microsoft.graph.servicePrincipal",
        "id": row.id,
        "appId": row.app_id,
        "displayName": row.display_name,
        "accountEnabled": row.account_enabled,
        "servicePrincipalType": "Application",
        "signInAudience": row.sign_in_audience,
    }


USERS = Collection(
    name="users",
    model=EntraUser,
    columns={
        "displayName": EntraUser.display_name,
        "userPrincipalName": EntraUser.user_principal_name,
        "mailNickname": EntraUser.mail_nickname,
    },
    select_fields=frozenset(
        {
            "id",
            "displayName",
            "userPrincipalName",
            "mailNickname",
            "accountEnabled",
            "createdDateTime",
            "passwordPolicies",
        }
    ),
    order_columns={
        "displayName": EntraUser.display_name,
        "userPrincipalName": EntraUser.user_principal_name,
        "createdDateTime": EntraUser.created_at,
    },
    to_json=user_json,
)

GROUPS = Collection(
    name="groups",
    model=EntraGroup,
    columns={"displayName": EntraGroup.display_name, "mailNickname": EntraGroup.mail_nickname},
    select_fields=frozenset(
        {
            "id",
            "displayName",
            "description",
            "mailNickname",
            "mail",
            "mailEnabled",
            "securityEnabled",
            "groupTypes",
            "createdDateTime",
        }
    ),
    order_columns={
        "displayName": EntraGroup.display_name,
        "createdDateTime": EntraGroup.created_at,
    },
    to_json=group_json,
)

SERVICE_PRINCIPALS = Collection(
    name="servicePrincipals",
    model=EntraServicePrincipal,
    columns={
        "displayName": EntraServicePrincipal.display_name,
        "appId": EntraServicePrincipal.app_id,
    },
    select_fields=frozenset(
        {"id", "appId", "displayName", "accountEnabled", "servicePrincipalType", "signInAudience"}
    ),
    order_columns={
        "displayName": EntraServicePrincipal.display_name,
        "appId": EntraServicePrincipal.app_id,
    },
    to_json=sp_json,
)

BY_KIND = {"user": USERS, "group": GROUPS, "servicePrincipal": SERVICE_PRINCIPALS}
