"""identity services: Cognito, Identity Platform, Entra and Oracle IAM tables, and the key prefix

Revision ID: a3d9e52cb7f4
Revises: f2c8d41ba6e3
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a3d9e52cb7f4"
down_revision: str | Sequence[str] | None = "f2c8d41ba6e3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB = postgresql.JSONB
EMPTY_OBJECT = sa.text("'{}'::jsonb")
EMPTY_LIST = sa.text("'[]'::jsonb")


def _now() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _stamps() -> list[sa.Column]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def _pool_ref(table: str) -> sa.Column:
    return sa.Column(
        "pool_id",
        sa.String(),
        sa.ForeignKey(f"{table}.id", ondelete="CASCADE"),
        nullable=False,
    )


def _cognito() -> None:
    op.create_table(
        "cloud_cognito_pools",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("owner_key", sa.String(), nullable=False),
        sa.Column("config", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("key_id", sa.String(), nullable=False),
        sa.Column("signing_key", sa.LargeBinary(), nullable=False),
        sa.Column("public_key", sa.String(), nullable=False),
        *_stamps(),
    )
    op.create_table(
        "cloud_cognito_clients",
        sa.Column("id", sa.String(), primary_key=True),
        _pool_ref("cloud_cognito_pools"),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("config", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("secret", sa.LargeBinary(), nullable=True),
        *_stamps(),
    )
    op.create_table(
        "cloud_cognito_users",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _pool_ref("cloud_cognito_pools"),
        sa.Column("username", sa.String(), nullable=False),
        sa.Column("sub", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("attributes", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("mfa_secret", sa.LargeBinary(), nullable=True),
        sa.Column("mfa_on", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("mfa_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("mfa_step", sa.Integer(), nullable=True),
        sa.Column("failed_tries", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tokens_valid_from", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
        sa.UniqueConstraint("pool_id", "username"),
    )
    op.create_index("ix_cloud_cognito_users_sub", "cloud_cognito_users", ["sub"])
    op.create_table(
        "cloud_cognito_groups",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _pool_ref("cloud_cognito_pools"),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("config", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        *_stamps(),
        sa.UniqueConstraint("pool_id", "name"),
    )
    op.create_table(
        "cloud_cognito_members",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _pool_ref("cloud_cognito_pools"),
        sa.Column("group_name", sa.String(), nullable=False),
        sa.Column("sub", sa.String(), nullable=False),
        sa.UniqueConstraint("pool_id", "group_name", "sub"),
    )
    op.create_table(
        "cloud_cognito_codes",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        _pool_ref("cloud_cognito_pools"),
        sa.Column("sub", sa.String(), nullable=False),
        sa.Column("purpose", sa.String(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("used", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _now(),
    )
    op.create_index("ix_cloud_cognito_codes_sub", "cloud_cognito_codes", ["sub"])
    op.create_table(
        "cloud_cognito_sessions",
        sa.Column("id", sa.String(), primary_key=True),
        _pool_ref("cloud_cognito_pools"),
        sa.Column("client_id", sa.String(), nullable=False),
        sa.Column("sub", sa.String(), nullable=False),
        sa.Column("digest", sa.String(), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        _now(),
    )
    op.create_index("ix_cloud_cognito_sessions_sub", "cloud_cognito_sessions", ["sub"])
    op.create_table(
        "cloud_cognito_identity_pools",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("owner_key", sa.String(), nullable=False),
        sa.Column("config", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("roles", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("role_mappings", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("key_id", sa.String(), nullable=False),
        sa.Column("signing_key", sa.LargeBinary(), nullable=False),
        sa.Column("public_key", sa.String(), nullable=False),
        *_stamps(),
    )
    op.create_table(
        "cloud_cognito_identities",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "pool_id",
            sa.String(),
            sa.ForeignKey("cloud_cognito_identity_pools.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("logins", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        *_stamps(),
    )
    op.create_index("ix_cloud_cognito_identities_pool_id", "cloud_cognito_identities", ["pool_id"])


def _entra() -> None:
    op.create_table(
        "entra_apps",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("app_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column(
            "sign_in_audience", sa.Text(), nullable=False, server_default=sa.text("'AzureADMyOrg'")
        ),
        sa.Column("identifier_uris", JSONB, nullable=False, server_default=EMPTY_LIST),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("app_id", name="entra_apps_app_id_key"),
    )
    op.create_table(
        "entra_app_secrets",
        sa.Column("key_id", sa.Text(), primary_key=True),
        sa.Column(
            "app_object_id",
            sa.Text(),
            sa.ForeignKey("entra_apps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("display_name", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("hint", sa.Text(), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("secret", sa.LargeBinary(), nullable=False),
    )
    op.create_index("ix_entra_app_secrets_app_object_id", "entra_app_secrets", ["app_object_id"])
    op.create_table(
        "entra_extension_properties",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column(
            "app_object_id",
            sa.Text(),
            sa.ForeignKey("entra_apps.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("data_type", sa.Text(), nullable=False),
        sa.Column("is_multi_valued", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("target_objects", JSONB, nullable=False, server_default=EMPTY_LIST),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("app_object_id", "name", name="entra_extension_properties_name_key"),
    )
    op.create_index(
        "entra_extension_properties_app_idx", "entra_extension_properties", ["app_object_id"]
    )


def _entra_graph() -> None:
    """The Graph users, groups, service principals, memberships and the change log of the delta
    calls."""
    op.create_table(
        "entra_users",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("user_principal_name", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("mail_nickname", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("account_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("force_change", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("password_policies", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("user_principal_name", name="entra_users_upn_key"),
    )
    op.create_table(
        "entra_groups",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("mail_nickname", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("mail_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column(
            "security_enabled", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("group_types", JSONB, nullable=False, server_default=EMPTY_LIST),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "entra_service_principals",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("app_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("account_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "sign_in_audience", sa.Text(), nullable=False, server_default=sa.text("'AzureADMyOrg'")
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("app_id", name="entra_sp_app_id_key"),
    )
    op.create_table(
        "entra_group_members",
        sa.Column(
            "group_id",
            sa.Text(),
            sa.ForeignKey("entra_groups.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("member_id", sa.Text(), primary_key=True),
        sa.Column("role", sa.Text(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("entra_group_members_member_idx", "entra_group_members", ["member_id"])
    op.create_table(
        "entra_directory_roles",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("role_template_id", sa.Text(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=sa.text("''")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("role_template_id", name="entra_directory_roles_template_key"),
    )
    op.create_table(
        "entra_role_members",
        sa.Column(
            "role_id",
            sa.Text(),
            sa.ForeignKey("entra_directory_roles.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("member_id", sa.Text(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("entra_role_members_member_idx", "entra_role_members", ["member_id"])
    op.create_table(
        "entra_changes",
        sa.Column("seq", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("object_id", sa.Text(), nullable=False),
        sa.Column("removed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("member_id", sa.Text(), nullable=True),
        sa.Column("role", sa.Text(), nullable=True),
    )
    op.create_index("entra_changes_kind_seq_idx", "entra_changes", ["kind", "seq"])
    op.create_table(
        "entra_deleted_items",
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("snapshot", JSONB, nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("entra_deleted_items_at_idx", "entra_deleted_items", ["deleted_at"])


def _entra_signin() -> None:
    op.create_table(
        "entra_signin_states",
        sa.Column(
            "user_id",
            sa.Text(),
            sa.ForeignKey("entra_users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("totp_secret", sa.LargeBinary(), nullable=True),
        sa.Column("totp_pending", sa.LargeBinary(), nullable=True),
        sa.Column("totp_last_step", sa.BigInteger(), nullable=False, server_default=sa.text("-1")),
        sa.Column("failures", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_sign_in_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "entra_app_redirects",
        sa.Column(
            "app_object_id",
            sa.Text(),
            sa.ForeignKey("entra_apps.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("kind", sa.Text(), primary_key=True),
        sa.Column("uri", sa.Text(), primary_key=True),
    )
    op.create_table(
        "entra_consents",
        sa.Column(
            "user_id",
            sa.Text(),
            sa.ForeignKey("entra_users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("client_id", sa.Text(), primary_key=True),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "entra_auth_codes",
        sa.Column("code_hash", sa.Text(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Text(),
            sa.ForeignKey("entra_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("redirect_uri", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("code_challenge", sa.Text(), nullable=False),
        sa.Column("nonce", sa.Text(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_index("ix_entra_auth_codes_user_id", "entra_auth_codes", ["user_id"])
    op.create_table(
        "entra_device_codes",
        sa.Column("device_hash", sa.Text(), primary_key=True),
        sa.Column("user_code", sa.Text(), nullable=False),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column(
            "user_id", sa.Text(), sa.ForeignKey("entra_users.id", ondelete="CASCADE"), nullable=True
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("interval", sa.Integer(), nullable=False, server_default=sa.text("5")),
        sa.Column("last_poll_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("declined", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.UniqueConstraint("user_code", name="entra_device_codes_user_code_key"),
    )
    op.create_table(
        "entra_refresh_tokens",
        sa.Column("token_hash", sa.Text(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Text(),
            sa.ForeignKey("entra_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("client_id", sa.Text(), nullable=False),
        sa.Column("scope", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_entra_refresh_tokens_user_id", "entra_refresh_tokens", ["user_id"])
    op.create_table(
        "entra_signin_codes",
        sa.Column(
            "user_id",
            sa.Text(),
            sa.ForeignKey("entra_users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("code_hash", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_table(
        "entra_password_attempts",
        sa.Column("upn", sa.Text(), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=True),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
    )


def _google() -> None:
    op.create_table(
        "cloud_identity_projects",
        sa.Column("project", sa.String(255), primary_key=True),
        sa.Column("api_key", sa.String(64), nullable=False, unique=True),
        sa.Column("config", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        _now(),
    )
    op.create_table(
        "cloud_identity_users",
        sa.Column("project", sa.String(255), primary_key=True),
        sa.Column("local_id", sa.String(128), primary_key=True),
        sa.Column("email", sa.String(320), nullable=True),
        sa.Column("email_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("display_name", sa.String(256), nullable=True),
        sa.Column("photo_url", sa.Text(), nullable=True),
        sa.Column("phone_number", sa.String(32), nullable=True),
        sa.Column("disabled", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("valid_since", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("custom_attributes", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        _now(),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("password_updated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "cloud_identity_users_email",
        "cloud_identity_users",
        ["project", "email"],
        unique=True,
        postgresql_where=sa.text("email IS NOT NULL"),
    )
    op.create_index(
        "cloud_identity_users_phone",
        "cloud_identity_users",
        ["project", "phone_number"],
        unique=True,
        postgresql_where=sa.text("phone_number IS NOT NULL"),
    )
    op.create_table(
        "cloud_identity_refresh",
        sa.Column("token_hash", sa.String(64), primary_key=True),
        sa.Column("project", sa.String(255), nullable=False),
        sa.Column("local_id", sa.String(128), nullable=False),
        _now(),
    )
    op.create_table(
        "cloud_identity_factors",
        sa.Column("enrollment_id", sa.String(64), primary_key=True),
        sa.Column("project", sa.String(255), nullable=False),
        sa.Column("local_id", sa.String(128), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False, server_default=sa.text("'totp'")),
        sa.Column("display_name", sa.String(256), nullable=True),
        sa.Column("secret", sa.LargeBinary(), nullable=False),
        sa.Column("session_hash", sa.String(64), nullable=True),
        sa.Column("enrolled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_step", sa.Integer(), nullable=False, server_default=sa.text("-1")),
    )
    op.create_table(
        "cloud_identity_codes",
        sa.Column("code_hash", sa.String(64), primary_key=True),
        sa.Column("project", sa.String(255), nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("local_id", sa.String(128), nullable=True),
        sa.Column("request_type", sa.String(40), nullable=False),
        sa.Column("new_email", sa.String(320), nullable=True),
        _now(),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "cloud_identity_attempts",
        sa.Column("project", sa.String(255), primary_key=True),
        sa.Column("email", sa.String(320), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column(
            "window_start", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
    )


def _oracle() -> None:
    op.create_table(
        "cloud_oci_users",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenancy", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False, server_default=sa.text("''")),
        sa.Column("email", sa.String(), nullable=True),
        sa.Column("db_user_name", sa.String(), nullable=True),
        sa.Column("blocked", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("capabilities", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("tags", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        sa.Column("ui_password_hash", sa.String(), nullable=True),
        sa.Column("ui_password_at", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
        sa.UniqueConstraint("tenancy", "name"),
    )
    op.create_table(
        "cloud_oci_groups",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenancy", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False, server_default=sa.text("''")),
        sa.Column("tags", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        *_stamps(),
        sa.UniqueConstraint("tenancy", "name"),
    )
    op.create_table(
        "cloud_oci_memberships",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenancy", sa.String(), nullable=False),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_oci_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "group_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_oci_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        _now(),
        sa.UniqueConstraint("user_id", "group_id"),
    )
    op.create_table(
        "cloud_oci_policies",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenancy", sa.String(), nullable=False),
        sa.Column("compartment", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False, server_default=sa.text("''")),
        sa.Column("statements", JSONB, nullable=False, server_default=EMPTY_LIST),
        sa.Column("version_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("tags", JSONB, nullable=False, server_default=EMPTY_OBJECT),
        *_stamps(),
        sa.UniqueConstraint("tenancy", "name"),
    )
    op.create_table(
        "cloud_oci_credentials",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenancy", sa.String(), nullable=False),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_oci_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False, server_default=sa.text("''")),
        sa.Column("display_name", sa.String(), nullable=False, server_default=sa.text("''")),
        sa.Column("fingerprint", sa.String(), nullable=False, server_default=sa.text("''")),
        sa.Column("public_pem", sa.String(), nullable=True),
        sa.Column("secret_hash", sa.String(), nullable=True),
        sa.Column("inactive", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        *_stamps(),
    )
    op.create_table(
        "cloud_oci_mfa_devices",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        sa.Column("tenancy", sa.String(), nullable=False),
        sa.Column(
            "user_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_oci_users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seed_sealed", sa.LargeBinary(), nullable=True),
        sa.Column("activated", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("failures", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_step", sa.BigInteger(), nullable=False, server_default=sa.text("-1")),
        *_stamps(),
    )


def upgrade() -> None:
    op.add_column("cloud_keys", sa.Column("identity_prefix", sa.String(), nullable=True))
    _cognito()
    _entra()
    _entra_graph()
    _entra_signin()
    _google()
    _oracle()


def downgrade() -> None:
    for table in (
        "entra_password_attempts",
        "entra_signin_codes",
        "entra_refresh_tokens",
        "entra_device_codes",
        "entra_auth_codes",
        "entra_consents",
        "entra_app_redirects",
        "entra_signin_states",
        "entra_changes",
        "entra_deleted_items",
        "entra_role_members",
        "entra_directory_roles",
        "entra_group_members",
        "entra_service_principals",
        "entra_groups",
        "entra_users",
        "cloud_oci_mfa_devices",
        "cloud_oci_credentials",
        "cloud_oci_policies",
        "cloud_oci_memberships",
        "cloud_oci_groups",
        "cloud_oci_users",
        "cloud_identity_attempts",
        "cloud_identity_codes",
        "cloud_identity_factors",
        "cloud_identity_refresh",
        "cloud_identity_users",
        "cloud_identity_projects",
        "entra_extension_properties",
        "entra_app_secrets",
        "entra_apps",
        "cloud_cognito_identities",
        "cloud_cognito_identity_pools",
        "cloud_cognito_sessions",
        "cloud_cognito_codes",
        "cloud_cognito_members",
        "cloud_cognito_groups",
        "cloud_cognito_users",
        "cloud_cognito_clients",
        "cloud_cognito_pools",
    ):
        op.drop_table(table)
    op.drop_column("cloud_keys", "identity_prefix")
