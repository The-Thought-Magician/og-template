"""our own mail server: domains, accounts, folders, messages, queue, filters and limits

Revision ID: e71d296afb38
Revises: d60c185fea27
Create Date: 2027-01-01

Written from app/mailserver/tables_mail.py and tables_imap.py. Nothing in it was run.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e71d296afb38"
down_revision: str | Sequence[str] | None = "d60c185fea27"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def key() -> sa.Column[sa.Uuid[object]]:
    return sa.Column("id", sa.Uuid(), primary_key=True)


# Every helper makes a NOT NULL column unless nullable=True is passed, the same as the models,
# where only `Mapped[X | None]` columns are nullable.


def owned_by(
    name: str, table: str, *, nullable: bool = False, ondelete: str = "CASCADE"
) -> sa.Column[sa.Uuid[object]]:
    return sa.Column(
        name, sa.Uuid(), sa.ForeignKey(f"{table}.id", ondelete=ondelete), nullable=nullable
    )


def text(name: str, *, nullable: bool = False) -> sa.Column[str]:
    return sa.Column(name, sa.String(), nullable=nullable)


def flag(name: str, default: bool) -> sa.Column[bool]:
    server_default = sa.true() if default else sa.false()
    return sa.Column(name, sa.Boolean(), nullable=False, server_default=server_default)


def count(name: str, *, default: int | None = None) -> sa.Column[int]:
    server_default = None if default is None else str(default)
    return sa.Column(name, sa.BigInteger(), nullable=False, server_default=server_default)


def when(name: str, *, nullable: bool = False, now: bool = False) -> sa.Column[sa.DateTime]:
    server_default = sa.func.now() if now else None
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=server_default,
    )


def blob(name: str, *, nullable: bool = False) -> sa.Column[bytes]:
    return sa.Column(name, sa.LargeBinary(), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "mailsrv_domains",
        key(),
        sa.Column("name", sa.String(), nullable=False),
        flag("enabled", True),
        sa.Column("dkim_selector", sa.String(), nullable=False, server_default="mail"),
        blob("dkim_private", nullable=True),
        text("dkim_public", nullable=True),
        when("created_at", now=True),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "mailsrv_accounts",
        key(),
        owned_by("domain_id", "mailsrv_domains"),
        sa.Column("local_part", sa.String(), nullable=False),
        text("password_hash", nullable=True),
        flag("enabled", True),
        count("quota_bytes"),
        count("used_bytes", default=0),
        count("next_uid", default=1),
        count("modseq", default=1),
        sa.Column("failed_logins", sa.Integer(), nullable=False, server_default="0"),
        when("locked_until", nullable=True),
        when("created_at", now=True),
        sa.UniqueConstraint("domain_id", "local_part"),
    )
    op.create_index("ix_mailsrv_accounts_domain_id", "mailsrv_accounts", ["domain_id"])

    op.create_table(
        "mailsrv_aliases",
        key(),
        owned_by("domain_id", "mailsrv_domains"),
        sa.Column("local_part", sa.String(), nullable=False),
        sa.Column("target", sa.String(), nullable=False),
        when("created_at", now=True),
        sa.UniqueConstraint("domain_id", "local_part"),
    )
    op.create_index("ix_mailsrv_aliases_domain_id", "mailsrv_aliases", ["domain_id"])

    op.create_table(
        "mailsrv_app_passwords",
        key(),
        owned_by("account_id", "mailsrv_accounts"),
        sa.Column("label", sa.String(), nullable=False),
        sa.Column("password_hash", sa.String(), nullable=False),
        when("last_used_at", nullable=True),
        when("revoked_at", nullable=True),
        when("created_at", now=True),
    )
    op.create_index("ix_mailsrv_app_passwords_account_id", "mailsrv_app_passwords", ["account_id"])

    op.create_table(
        "mailsrv_folders",
        key(),
        owned_by("account_id", "mailsrv_accounts"),
        sa.Column("name", sa.String(), nullable=False),
        text("special_use", nullable=True),
        count("uidvalidity"),
        flag("subscribed", True),
        sa.UniqueConstraint("account_id", "name"),
    )
    op.create_index("ix_mailsrv_folders_account_id", "mailsrv_folders", ["account_id"])

    op.create_table(
        "mailsrv_items",
        key(),
        owned_by("account_id", "mailsrv_accounts"),
        owned_by("folder_id", "mailsrv_folders"),
        count("uid"),
        count("modseq"),
        sa.Column("flags", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        when("internal_date"),
        count("size"),
        blob("raw"),
        sa.UniqueConstraint("folder_id", "uid"),
    )
    op.create_index("ix_mailsrv_items_account_id", "mailsrv_items", ["account_id"])
    op.create_index("ix_mailsrv_items_folder_modseq", "mailsrv_items", ["folder_id", "modseq"])

    op.create_table(
        "mailsrv_outbound",
        key(),
        owned_by("account_id", "mailsrv_accounts", nullable=True, ondelete="SET NULL"),
        sa.Column("sender", sa.String(), nullable=False),
        sa.Column("recipient", sa.String(), nullable=False),
        sa.Column("recipient_domain", sa.String(), nullable=False),
        blob("raw"),
        text("dsn_ret", nullable=True),
        text("dsn_envid", nullable=True),
        text("dsn_notify", nullable=True),
        text("dsn_orcpt", nullable=True),
        sa.Column("status", sa.String(), nullable=False, server_default="queued"),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        when("next_attempt_at", now=True),
        when("leased_until", nullable=True),
        text("last_error", nullable=True),
        flag("used_tls", False),
        when("created_at", now=True),
        when("finished_at", nullable=True),
    )
    op.create_index("ix_mailsrv_outbound_account_id", "mailsrv_outbound", ["account_id"])
    op.create_index(
        "ix_mailsrv_outbound_recipient_domain", "mailsrv_outbound", ["recipient_domain"]
    )
    op.create_index("ix_mailsrv_outbound_due", "mailsrv_outbound", ["next_attempt_at"])

    op.create_table(
        "mailsrv_greylist",
        sa.Column("key", sa.String(), primary_key=True),
        when("first_seen"),
        when("passed_at", nullable=True),
    )

    op.create_table(
        "mailsrv_blocks",
        key(),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("value", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False, server_default=""),
        when("created_at", now=True),
        sa.UniqueConstraint("kind", "value"),
    )

    op.create_table(
        "mailsrv_rate",
        sa.Column("key", sa.String(), primary_key=True),
        count("count", default=0),
        when("expires_at"),
    )

    op.create_table(
        "mailsrv_expunged",
        key(),
        owned_by("account_id", "mailsrv_accounts"),
        owned_by("folder_id", "mailsrv_folders"),
        count("uid"),
        count("modseq"),
        when("created_at", now=True),
    )
    op.create_index("ix_mailsrv_expunged_account_id", "mailsrv_expunged", ["account_id"])
    op.create_index(
        "ix_mailsrv_expunged_folder_modseq", "mailsrv_expunged", ["folder_id", "modseq"]
    )

    op.create_table(
        "mailsrv_sieve_scripts",
        key(),
        owned_by("account_id", "mailsrv_accounts"),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        flag("active", False),
        when("updated_at", now=True),
        sa.UniqueConstraint("account_id", "name"),
    )
    op.create_index("ix_mailsrv_sieve_scripts_account_id", "mailsrv_sieve_scripts", ["account_id"])
    op.create_index(
        "ix_mailsrv_sieve_scripts_one_active",
        "mailsrv_sieve_scripts",
        ["account_id"],
        unique=True,
        postgresql_where=sa.text("active"),
    )


def downgrade() -> None:
    op.drop_table("mailsrv_sieve_scripts")
    op.drop_table("mailsrv_expunged")
    op.drop_table("mailsrv_rate")
    op.drop_table("mailsrv_blocks")
    op.drop_table("mailsrv_greylist")
    op.drop_table("mailsrv_outbound")
    op.drop_table("mailsrv_items")
    op.drop_table("mailsrv_folders")
    op.drop_table("mailsrv_app_passwords")
    op.drop_table("mailsrv_aliases")
    op.drop_table("mailsrv_accounts")
    op.drop_table("mailsrv_domains")
