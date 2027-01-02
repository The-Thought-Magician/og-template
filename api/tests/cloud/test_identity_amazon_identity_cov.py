"""The identity pools of Amazon Cognito over the server: the settings a pool may take and the ones
refused, the pools a key sees, the guest and login identities that GetId makes, the open-id tokens
that GetOpenIdToken gives, the unlinking of logins, and the identities a key may list or delete.
Each test says what must hold and checks the names and the refusals the cloud would give."""

import base64
import json
from collections.abc import AsyncIterator, Iterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.auth import add_key
from app.cloud.identity import amazon_refused as refused_by
from app.cloud.identity.settings_amazon import amazon_settings

from .conftest import SECRET, Aws
from .test_identity_amazon_api import JSON, aws, pool_and_client  # noqa: F401
from .test_identity_amazon_signin_cov import confirmed_user, start, tokens_of

IDENTITY = "AWSCognitoIdentityService."
IDENTITY_SERVICE = "cognito-identity"
ISSUER = "https://cognito-identity.amazonaws.com"
UNAUTHENTICATED_OFF = "Unauthenticated access is disabled for this identity pool."
NO_PROVIDER = "This identity pool does not accept that login."
NOT_THIS_LOGIN = "The logins do not match this identity."
NOT_THIS_TOKEN = "The login token is not for this identity pool."
ONE_LOGIN = "Only one login at a time is checked on this machine."


def refusal_of(out: httpx.Response, status: int, code: str) -> str:
    assert out.status_code == status, out.text
    assert out.json()["__type"] == code
    return str(out.json()["message"])


def claims_of(token: str) -> dict[str, Any]:
    middle = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(middle + "=" * (-len(middle) % 4)))


@pytest.fixture
async def app_key(cloud: FastAPI) -> AsyncIterator[Aws]:
    # A key whose identity prefix is "app-": it may make and see only the pools named "app-...".
    async with cloud.state.sessions.begin() as session:
        await add_key(
            session, SECRET, None, None, "app-only", "app-only-secret", identity_prefix="app-"
        )
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Aws(http, "app-only", "app-only-secret")


@pytest.fixture
def one_pool_allowed(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("IDENTITY_AMAZON_POOL_LIMIT", "1")
    amazon_settings.cache_clear()
    yield
    amazon_settings.cache_clear()


async def admin_call(aws: Aws, op: str, body: dict[str, Any]) -> httpx.Response:
    headers = {"x-amz-target": IDENTITY + op, "content-type": JSON}
    return await aws.send("POST", "/", json.dumps(body).encode(), headers, IDENTITY_SERVICE)


async def open_call(aws: Aws, op: str, body: dict[str, Any]) -> httpx.Response:
    headers = {"x-amz-target": IDENTITY + op, "content-type": JSON}
    return await aws.http.post("/", content=json.dumps(body).encode(), headers=headers)


async def new_pool(aws: Aws, name: str = "guests", **more: Any) -> str:
    body = {"IdentityPoolName": name, "AllowUnauthenticatedIdentities": True} | more
    made = await admin_call(aws, "CreateIdentityPool", body)
    assert made.status_code == 200, made.text
    return str(made.json()["IdentityPoolId"])


async def guest_of(aws: Aws, pool_id: str) -> str:
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id})
    assert out.status_code == 200, out.text
    return str(out.json()["IdentityId"])


async def login_pool(aws: Aws) -> tuple[str, str, str]:
    """A user pool with one user, and the ID token of that user as (pool, client, token)."""
    user_pool_id, client_id = await pool_and_client(aws)
    await confirmed_user(aws, user_pool_id, "ana")
    token = tokens_of(await start(aws, client_id, "ana"))["IdToken"]
    return user_pool_id, client_id, token


def accepting(user_pool_id: str, client_id: str) -> dict[str, Any]:
    provider = f"cognito-idp.us-east-1.amazonaws.com/{user_pool_id}"
    return {"CognitoIdentityProviders": [{"ProviderName": provider, "ClientId": client_id}]}


def provider_of(user_pool_id: str) -> str:
    return f"cognito-idp.us-east-1.amazonaws.com/{user_pool_id}"


async def login_identity(aws: Aws, pool_id: str, provider: str, token: str) -> str:
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id, "Logins": {provider: token}})
    assert out.status_code == 200, out.text
    return str(out.json()["IdentityId"])


# Creating a pool: the settings it may take, and the ones it may not.


async def test_a_made_pool_is_read_back_with_its_settings_and_the_defaults(aws: Aws) -> None:
    made = await admin_call(
        aws,
        "CreateIdentityPool",
        {
            "IdentityPoolName": "guests",
            "AllowUnauthenticatedIdentities": True,
            "AllowClassicFlow": True,
            "IdentityPoolTags": {"team": "ids"},
        },
    )
    assert made.status_code == 200, made.text
    pool_id = made.json()["IdentityPoolId"]
    assert pool_id.startswith("us-east-1:")
    read = await admin_call(aws, "DescribeIdentityPool", {"IdentityPoolId": pool_id})
    assert read.json() == {
        "IdentityPoolId": pool_id,
        "IdentityPoolName": "guests",
        "AllowUnauthenticatedIdentities": True,
        "AllowClassicFlow": True,
        "SupportedLoginProviders": {},
        "OpenIdConnectProviderARNs": [],
        "SamlProviderARNs": [],
        "IdentityPoolTags": {"team": "ids"},
        "CognitoIdentityProviders": [],
    }


async def test_a_setting_that_is_not_a_pool_setting_is_named_and_refused(aws: Aws) -> None:
    out = await admin_call(
        aws,
        "CreateIdentityPool",
        {"IdentityPoolName": "guests", "AllowUnauthenticatedIdentities": True, "Bogus": 1},
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "Bogus is not a setting of an identity pool."


async def test_a_pool_that_does_not_say_whether_guests_are_allowed_is_refused(aws: Aws) -> None:
    out = await admin_call(aws, "CreateIdentityPool", {"IdentityPoolName": "guests"})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "AllowUnauthenticatedIdentities is required."


@pytest.mark.parametrize(
    ("setting", "value", "message"),
    [
        ("DeveloperProviderName", "dev", refused_by.DEVELOPER),
        ("OpenIdConnectProviderARNs", ["arn:oidc"], refused_by.OUTSIDE),
        ("SamlProviderARNs", ["arn:saml"], refused_by.OUTSIDE),
        ("SupportedLoginProviders", {"accounts.google.com": "id"}, refused_by.OUTSIDE),
    ],
)
async def test_a_login_kind_this_machine_does_not_run_is_refused_in_plain_words(
    aws: Aws, setting: str, value: object, message: str
) -> None:
    body = {"IdentityPoolName": "guests", "AllowUnauthenticatedIdentities": True, setting: value}
    out = await admin_call(aws, "CreateIdentityPool", body)
    assert refusal_of(out, 400, "OperationNotEnabledException") == message


@pytest.mark.parametrize(
    ("providers", "message"),
    [
        ("user-pool", "CognitoIdentityProviders must be a list."),
        (["user-pool"], "CognitoIdentityProviders must be a list of provider structures."),
        (
            [{"ProviderName": "cognito-idp.us-east-1.amazonaws.com/x"}],
            "Each Cognito provider needs a ProviderName and a ClientId.",
        ),
    ],
)
async def test_a_cognito_provider_list_of_the_wrong_shape_is_refused(
    aws: Aws, providers: object, message: str
) -> None:
    body = {
        "IdentityPoolName": "guests",
        "AllowUnauthenticatedIdentities": True,
        "CognitoIdentityProviders": providers,
    }
    out = await admin_call(aws, "CreateIdentityPool", body)
    assert refusal_of(out, 400, "InvalidParameterException") == message


async def test_a_key_may_make_only_the_pools_its_limit_allows(
    aws: Aws, one_pool_allowed: None
) -> None:
    await new_pool(aws, "first")
    out = await admin_call(
        aws,
        "CreateIdentityPool",
        {"IdentityPoolName": "second", "AllowUnauthenticatedIdentities": True},
    )
    message = refusal_of(out, 400, "LimitExceededException")
    assert message == "This key has made as many identity pools as it may."


async def test_a_key_may_not_make_a_pool_whose_name_its_prefix_does_not_allow(
    app_key: Aws,
) -> None:
    out = await admin_call(
        app_key,
        "CreateIdentityPool",
        {"IdentityPoolName": "other", "AllowUnauthenticatedIdentities": True},
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "This key may not make an identity pool with that name."


# Reading, changing and deleting a pool, and the pools a key may list.


async def test_a_pool_that_is_not_there_is_reported_as_missing(aws: Aws) -> None:
    out = await admin_call(aws, "DescribeIdentityPool", {"IdentityPoolId": "us-east-1:nope"})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == "Identity pool us-east-1:nope does not exist."


async def test_a_pool_another_key_made_is_reported_as_missing_to_the_other_key(
    aws: Aws, app_key: Aws
) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await admin_call(app_key, "DescribeIdentityPool", {"IdentityPoolId": pool_id})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == f"Identity pool {pool_id} does not exist."


async def test_an_update_changes_the_name_and_settings_the_pool_is_given(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await admin_call(
        aws,
        "UpdateIdentityPool",
        {
            "IdentityPoolId": pool_id,
            "IdentityPoolName": "renamed",
            "AllowUnauthenticatedIdentities": False,
            "IdentityPoolTags": {"env": "test"},
        },
    )
    assert out.status_code == 200, out.text
    assert out.json()["IdentityPoolName"] == "renamed"
    assert out.json()["AllowUnauthenticatedIdentities"] is False
    read = await admin_call(aws, "DescribeIdentityPool", {"IdentityPoolId": pool_id})
    assert read.json()["IdentityPoolName"] == "renamed"
    assert read.json()["IdentityPoolTags"] == {"env": "test"}


async def test_an_update_without_the_guest_setting_is_refused(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await admin_call(
        aws, "UpdateIdentityPool", {"IdentityPoolId": pool_id, "IdentityPoolName": "guests"}
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "AllowUnauthenticatedIdentities is required."


async def test_an_update_to_a_name_the_key_may_not_use_is_refused(app_key: Aws) -> None:
    pool_id = await new_pool(app_key, "app-one")
    out = await admin_call(
        app_key,
        "UpdateIdentityPool",
        {
            "IdentityPoolId": pool_id,
            "IdentityPoolName": "other",
            "AllowUnauthenticatedIdentities": True,
        },
    )
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "This key may not name an identity pool that way."


async def test_a_deleted_pool_is_reported_as_missing_afterwards(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    assert (
        await admin_call(aws, "DeleteIdentityPool", {"IdentityPoolId": pool_id})
    ).status_code == 200
    out = await admin_call(aws, "DescribeIdentityPool", {"IdentityPoolId": pool_id})
    refusal_of(out, 400, "ResourceNotFoundException")


async def test_a_pool_another_key_made_is_not_deleted_by_the_other_key(
    aws: Aws, app_key: Aws
) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await admin_call(app_key, "DeleteIdentityPool", {"IdentityPoolId": pool_id})
    refusal_of(out, 400, "ResourceNotFoundException")
    still = await admin_call(aws, "DescribeIdentityPool", {"IdentityPoolId": pool_id})
    assert still.status_code == 200


async def test_listing_pools_needs_a_page_size(aws: Aws) -> None:
    out = await admin_call(aws, "ListIdentityPools", {})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "MaxResults is required."


async def test_a_page_of_pools_has_a_token_that_gives_the_rest(aws: Aws) -> None:
    made = [await new_pool(aws, f"pool-{i}") for i in range(3)]
    first = await admin_call(aws, "ListIdentityPools", {"MaxResults": 2})
    assert first.status_code == 200, first.text
    assert len(first.json()["IdentityPools"]) == 2
    second = await admin_call(
        aws, "ListIdentityPools", {"MaxResults": 2, "NextToken": first.json()["NextToken"]}
    )
    assert second.status_code == 200, second.text
    assert "NextToken" not in second.json()
    listed = [
        p["IdentityPoolId"] for p in first.json()["IdentityPools"] + second.json()["IdentityPools"]
    ]
    assert sorted(listed) == sorted(made)


async def test_a_key_lists_only_the_pools_it_made_under_its_prefix(aws: Aws, app_key: Aws) -> None:
    mine = await new_pool(app_key, "app-one")
    theirs = await new_pool(aws, "other")
    seen_by_app = await admin_call(app_key, "ListIdentityPools", {"MaxResults": 10})
    assert [p["IdentityPoolId"] for p in seen_by_app.json()["IdentityPools"]] == [mine]
    seen_by_all = await admin_call(aws, "ListIdentityPools", {"MaxResults": 10})
    assert [p["IdentityPoolId"] for p in seen_by_all.json()["IdentityPools"]] == [theirs]


async def test_a_key_with_no_identity_prefix_lists_no_identity_pools(
    aws: Aws, nothing: Aws
) -> None:
    await new_pool(aws, "guests")
    out = await admin_call(nothing, "ListIdentityPools", {"MaxResults": 10})
    assert out.status_code == 200, out.text
    assert out.json() == {"IdentityPools": []}


async def test_roles_of_a_pool_are_read_back_as_they_were_set(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    roles = {"authenticated": "arn:aws:iam::000000000000:role/members"}
    mappings = {"cognito-idp": {"Type": "Token", "AmbiguousRoleResolution": "Deny"}}
    body = {"IdentityPoolId": pool_id, "Roles": roles, "RoleMappings": mappings}
    assert (await admin_call(aws, "SetIdentityPoolRoles", body)).status_code == 200
    read = await admin_call(aws, "GetIdentityPoolRoles", {"IdentityPoolId": pool_id})
    assert read.json() == {"IdentityPoolId": pool_id, "Roles": roles, "RoleMappings": mappings}


async def test_role_mappings_that_are_not_a_map_are_refused(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    body = {"IdentityPoolId": pool_id, "Roles": {}, "RoleMappings": ["x"]}
    out = await admin_call(aws, "SetIdentityPoolRoles", body)
    assert refusal_of(out, 400, "InvalidParameterException") == "RoleMappings must be a map."


async def test_roles_of_another_keys_pool_are_reported_as_missing(aws: Aws, app_key: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await admin_call(app_key, "GetIdentityPoolRoles", {"IdentityPoolId": pool_id})
    refusal_of(out, 400, "ResourceNotFoundException")


# Guest and login identities: GetId.


async def test_a_guest_gets_an_identity_in_the_pool_region_when_guests_are_allowed(
    aws: Aws,
) -> None:
    pool_id = await new_pool(aws, "guests")
    identity = await guest_of(aws, pool_id)
    assert identity.startswith("us-east-1:")
    assert identity != await guest_of(aws, pool_id)


async def test_a_guest_is_refused_where_guests_are_not_allowed(aws: Aws) -> None:
    pool_id = await new_pool(aws, "members", AllowUnauthenticatedIdentities=False)
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id})
    assert refusal_of(out, 400, "NotAuthorizedException") == UNAUTHENTICATED_OFF


@pytest.mark.parametrize(("account", "accepted"), [("000000000000", True), ("111111111111", False)])
async def test_an_account_id_is_accepted_only_when_it_is_this_machines(
    aws: Aws, account: str, accepted: bool
) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id, "AccountId": account})
    if accepted:
        assert out.status_code == 200, out.text
    else:
        message = refusal_of(out, 400, "InvalidParameterException")
        assert message == "AccountId is not the account of this machine."


async def test_the_same_login_always_gets_the_same_identity(aws: Aws) -> None:
    user_pool_id, client_id, token = await login_pool(aws)
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, client_id))
    provider = provider_of(user_pool_id)
    first = await login_identity(aws, pool_id, provider, token)
    assert await login_identity(aws, pool_id, provider, token) == first


async def test_a_login_from_a_provider_the_pool_does_not_list_is_refused(aws: Aws) -> None:
    user_pool_id, _, token = await login_pool(aws)
    pool_id = await new_pool(aws, "members")
    out = await open_call(
        aws,
        "GetId",
        {"IdentityPoolId": pool_id, "Logins": {provider_of(user_pool_id): token}},
    )
    assert refusal_of(out, 400, "NotAuthorizedException") == NO_PROVIDER


async def test_two_logins_at_once_are_refused_as_not_built(aws: Aws) -> None:
    pool_id = await new_pool(aws, "members")
    logins = {"cognito-idp.us-east-1.amazonaws.com/a": "t1", "accounts.google.com": "t2"}
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id, "Logins": logins})
    assert refusal_of(out, 400, "OperationNotEnabledException") == ONE_LOGIN


@pytest.mark.parametrize("provider", ["accounts.google.com", "cognito-idp.us-east-1.amazonaws.com"])
async def test_a_login_that_is_not_a_cognito_user_pool_is_refused_as_outside(
    aws: Aws, provider: str
) -> None:
    pool_id = await new_pool(aws, "members")
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id, "Logins": {provider: "t"}})
    assert refusal_of(out, 400, "OperationNotEnabledException") == refused_by.OUTSIDE


async def test_a_token_from_another_user_pool_is_refused(aws: Aws) -> None:
    _, _, token = await login_pool(aws)
    other_pool_id, other_client_id = await pool_and_client(aws)
    pool_id = await new_pool(aws, "members", **accepting(other_pool_id, other_client_id))
    logins = {provider_of(other_pool_id): token}
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id, "Logins": logins})
    assert refusal_of(out, 400, "NotAuthorizedException") == NOT_THIS_TOKEN


async def test_a_token_for_a_client_the_pool_does_not_list_is_refused(aws: Aws) -> None:
    user_pool_id, _, token = await login_pool(aws)
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, "another-client"))
    logins = {provider_of(user_pool_id): token}
    out = await open_call(aws, "GetId", {"IdentityPoolId": pool_id, "Logins": logins})
    assert refusal_of(out, 400, "NotAuthorizedException") == NOT_THIS_TOKEN


# Open-id tokens: GetOpenIdToken.


async def test_an_open_id_token_for_an_identity_that_is_not_there_is_refused(aws: Aws) -> None:
    out = await open_call(aws, "GetOpenIdToken", {"IdentityId": "us-east-1:nobody"})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == "Identity us-east-1:nobody does not exist."


async def test_a_guest_gets_an_open_id_token_marked_unauthenticated(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    identity = await guest_of(aws, pool_id)
    out = await open_call(aws, "GetOpenIdToken", {"IdentityId": identity})
    assert out.status_code == 200, out.text
    claims = claims_of(out.json()["Token"])
    assert out.json()["IdentityId"] == identity
    assert claims["iss"] == ISSUER
    assert claims["sub"] == identity
    assert claims["aud"] == pool_id
    assert claims["amr"] == ["unauthenticated"]
    assert claims["exp"] - claims["iat"] == 600


async def test_a_login_identity_gets_an_open_id_token_marked_authenticated(aws: Aws) -> None:
    user_pool_id, client_id, token = await login_pool(aws)
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, client_id))
    provider = provider_of(user_pool_id)
    identity = await login_identity(aws, pool_id, provider, token)
    out = await open_call(
        aws, "GetOpenIdToken", {"IdentityId": identity, "Logins": {provider: token}}
    )
    assert out.status_code == 200, out.text
    assert claims_of(out.json()["Token"])["amr"] == ["authenticated"]
    assert claims_of(out.json()["Token"])["sub"] == identity


async def test_a_login_identity_asked_without_its_login_gets_no_token(aws: Aws) -> None:
    user_pool_id, client_id, token = await login_pool(aws)
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, client_id))
    identity = await login_identity(aws, pool_id, provider_of(user_pool_id), token)
    out = await open_call(aws, "GetOpenIdToken", {"IdentityId": identity})
    assert refusal_of(out, 400, "NotAuthorizedException") == NOT_THIS_LOGIN


async def test_a_login_identity_asked_with_another_users_login_gets_no_token(aws: Aws) -> None:
    user_pool_id, client_id, token = await login_pool(aws)
    await confirmed_user(aws, user_pool_id, "bo")
    other = tokens_of(await start(aws, client_id, "bo"))["IdToken"]
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, client_id))
    provider = provider_of(user_pool_id)
    identity = await login_identity(aws, pool_id, provider, token)
    out = await open_call(
        aws, "GetOpenIdToken", {"IdentityId": identity, "Logins": {provider: other}}
    )
    assert refusal_of(out, 400, "NotAuthorizedException") == NOT_THIS_LOGIN


async def test_a_guest_identity_gets_no_token_once_guests_are_switched_off(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    identity = await guest_of(aws, pool_id)
    switched = {"IdentityPoolId": pool_id, "IdentityPoolName": "guests"}
    await admin_call(
        aws, "UpdateIdentityPool", switched | {"AllowUnauthenticatedIdentities": False}
    )
    out = await open_call(aws, "GetOpenIdToken", {"IdentityId": identity})
    assert refusal_of(out, 400, "NotAuthorizedException") == UNAUTHENTICATED_OFF


# Unlinking a login.


async def test_unlinking_a_login_takes_it_off_the_identity(aws: Aws) -> None:
    user_pool_id, client_id, token = await login_pool(aws)
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, client_id))
    provider = provider_of(user_pool_id)
    identity = await login_identity(aws, pool_id, provider, token)
    unlinked = await open_call(
        aws,
        "UnlinkIdentity",
        {"IdentityId": identity, "Logins": {provider: token}, "LoginsToRemove": [provider]},
    )
    assert unlinked.status_code == 200, unlinked.text
    described = await admin_call(aws, "DescribeIdentity", {"IdentityId": identity})
    assert described.json()["Logins"] == []


async def test_unlinking_with_another_users_login_is_refused(aws: Aws) -> None:
    user_pool_id, client_id, token = await login_pool(aws)
    await confirmed_user(aws, user_pool_id, "bo")
    other = tokens_of(await start(aws, client_id, "bo"))["IdToken"]
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, client_id))
    provider = provider_of(user_pool_id)
    identity = await login_identity(aws, pool_id, provider, token)
    out = await open_call(
        aws,
        "UnlinkIdentity",
        {"IdentityId": identity, "Logins": {provider: other}, "LoginsToRemove": [provider]},
    )
    assert refusal_of(out, 400, "NotAuthorizedException") == NOT_THIS_LOGIN


async def test_unlinking_without_any_login_is_refused(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    identity = await guest_of(aws, pool_id)
    out = await open_call(aws, "UnlinkIdentity", {"IdentityId": identity, "LoginsToRemove": ["x"]})
    assert refusal_of(out, 400, "NotAuthorizedException") == NOT_THIS_LOGIN


# Describing and listing identities, and deleting them.


async def test_a_described_identity_lists_its_logins_and_its_dates(aws: Aws) -> None:
    user_pool_id, client_id, token = await login_pool(aws)
    pool_id = await new_pool(aws, "members", **accepting(user_pool_id, client_id))
    identity = await login_identity(aws, pool_id, provider_of(user_pool_id), token)
    out = await admin_call(aws, "DescribeIdentity", {"IdentityId": identity})
    assert out.status_code == 200, out.text
    described = out.json()
    assert described["IdentityId"] == identity
    assert described["Logins"] == [provider_of(user_pool_id)]
    assert isinstance(described["CreationDate"], float)
    assert isinstance(described["LastModifiedDate"], float)


async def test_describing_an_unknown_identity_reports_it_missing(aws: Aws) -> None:
    out = await admin_call(aws, "DescribeIdentity", {"IdentityId": "us-east-1:nobody"})
    message = refusal_of(out, 400, "ResourceNotFoundException")
    assert message == "Identity us-east-1:nobody does not exist."


async def test_describing_an_identity_of_another_keys_pool_reports_the_pool_missing(
    aws: Aws, app_key: Aws
) -> None:
    pool_id = await new_pool(aws, "guests")
    identity = await guest_of(aws, pool_id)
    out = await admin_call(app_key, "DescribeIdentity", {"IdentityId": identity})
    refusal_of(out, 400, "ResourceNotFoundException")


async def test_listing_identities_needs_a_page_size(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await admin_call(aws, "ListIdentities", {"IdentityPoolId": pool_id})
    assert refusal_of(out, 400, "InvalidParameterException") == "MaxResults is required."


async def test_a_page_of_identities_has_a_token_that_gives_the_rest(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    made = [await guest_of(aws, pool_id) for _ in range(3)]
    params: dict[str, Any] = {"IdentityPoolId": pool_id, "MaxResults": 2}
    first = await admin_call(aws, "ListIdentities", params)
    assert first.status_code == 200, first.text
    assert first.json()["IdentityPoolId"] == pool_id
    second = await admin_call(
        aws, "ListIdentities", params | {"NextToken": first.json()["NextToken"]}
    )
    assert "NextToken" not in second.json()
    listed = [i["IdentityId"] for i in first.json()["Identities"] + second.json()["Identities"]]
    assert sorted(listed) == sorted(made)


async def test_listing_identities_of_another_keys_pool_reports_the_pool_missing(
    aws: Aws, app_key: Aws
) -> None:
    pool_id = await new_pool(aws, "guests")
    out = await admin_call(app_key, "ListIdentities", {"IdentityPoolId": pool_id, "MaxResults": 5})
    refusal_of(out, 400, "ResourceNotFoundException")


async def test_deleting_identities_needs_at_least_one_identity(aws: Aws) -> None:
    out = await admin_call(aws, "DeleteIdentities", {"IdentityIdsToDelete": []})
    message = refusal_of(out, 400, "InvalidParameterException")
    assert message == "IdentityIdsToDelete is required."


async def test_an_identity_of_the_key_is_deleted_and_no_longer_listed(aws: Aws) -> None:
    pool_id = await new_pool(aws, "guests")
    gone = await guest_of(aws, pool_id)
    kept = await guest_of(aws, pool_id)
    out = await admin_call(aws, "DeleteIdentities", {"IdentityIdsToDelete": [gone]})
    assert out.json() == {"UnprocessedIdentityIds": []}
    listed = await admin_call(aws, "ListIdentities", {"IdentityPoolId": pool_id, "MaxResults": 9})
    assert [i["IdentityId"] for i in listed.json()["Identities"]] == [kept]


async def test_identities_that_are_missing_or_of_another_key_are_not_deleted(
    aws: Aws, app_key: Aws
) -> None:
    pool_id = await new_pool(aws, "guests")
    theirs = await guest_of(aws, pool_id)
    body = {"IdentityIdsToDelete": ["us-east-1:nobody", theirs]}
    out = await admin_call(app_key, "DeleteIdentities", body)
    assert out.json()["UnprocessedIdentityIds"] == [
        {"IdentityId": "us-east-1:nobody", "ErrorCode": "AccessDenied"},
        {"IdentityId": theirs, "ErrorCode": "AccessDenied"},
    ]
    still = await admin_call(aws, "DescribeIdentity", {"IdentityId": theirs})
    assert still.status_code == 200
