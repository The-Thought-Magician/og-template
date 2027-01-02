"""The identity dispatcher's address tests, and the table names that must not clash.

No database and no network: these read addresses and class attributes only.
"""

from app.cloud import identity
from app.cloud.identity import oracle, tables_google, tables_oracle

COGNITO = {"x-amz-target": "AWSCognitoIdentityProviderService.ListUsers"}
SECRETS = {"x-amz-target": "secretsmanager.GetSecretValue"}


def test_cognito_target_is_an_identity_call() -> None:
    assert identity.claims("/", COGNITO)


def test_secrets_manager_target_is_not_an_identity_call() -> None:
    assert not identity.claims("/", SECRETS)


def test_identity_platform_account_address_is_claimed_before_secrets() -> None:
    # The secrets calls claim every /v1/projects/ address; this one must be an identity call.
    assert identity.claims("/v1/projects/my-project/accounts", {})


def test_secret_manager_address_is_not_an_identity_call() -> None:
    assert not identity.claims("/v1/projects/my-project/secrets", {})


def test_oracle_iam_address_is_an_identity_call() -> None:
    assert identity.claims(oracle.PREFIX + "users", {})


def test_oracle_and_google_user_tables_have_different_names() -> None:
    # Both used to be cloud_identity_users, which made the two parts share one table.
    assert tables_oracle.OciUser.__tablename__ == "cloud_oci_users"
    assert tables_google.CloudIdentityUser.__tablename__ == "cloud_identity_users"
