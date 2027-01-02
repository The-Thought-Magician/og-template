"""network: API gateways, load balancers, DNS zones, certificates of the four clouds; key prefix

Revision ID: c5fb074ed916
Revises: b4eaf63dc805
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c5fb074ed916"
down_revision: str | Sequence[str] | None = "b4eaf63dc805"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMPTY_OBJECT = "'{}'::jsonb"
EMPTY_LIST = "'[]'::jsonb"


def text_col(name: str, *, null: bool = False, default: str | None = None) -> sa.Column:
    return sa.Column(name, sa.String(), nullable=null, server_default=default)


def key_col(name: str = "key") -> sa.Column:
    return sa.Column(name, sa.String(), primary_key=True)


def json_col(name: str, default: str = EMPTY_OBJECT) -> sa.Column:
    return sa.Column(name, postgresql.JSONB(), nullable=False, server_default=sa.text(default))


def time_col(name: str = "created_at", *, null: bool = False, now: bool = True) -> sa.Column:
    """A timestamp with time zone; `now` gives it the database clock as its default."""
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=null,
        server_default=sa.func.now() if now and not null else None,
    )


def big_id() -> sa.Column:
    return sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True)


def index(name: str, table: str, *columns: str) -> None:
    op.create_index(name, table, list(columns))


def upgrade() -> None:
    op.add_column("cloud_keys", sa.Column("network_prefix", sa.String(), nullable=True))
    _amazon()
    _google()
    _azure()
    _oracle()
    _acme()


def _acme() -> None:
    """The account key of each ACME directory, sealed with CLOUD_SECRET (tables_acme.py)."""
    op.create_table(
        "network_acme_accounts",
        sa.Column("directory", sa.String(), primary_key=True),
        sa.Column("email", sa.String(), primary_key=True, server_default=sa.text("''")),
        sa.Column("key_sealed", sa.LargeBinary(), nullable=False),
        time_col(),
    )


def _amazon() -> None:
    op.create_table(
        "network_amazon_apis",
        key_col("id"),
        text_col("kind"),
        text_col("name"),
        text_col("description", null=True),
        json_col("doc"),
        json_col("tags"),
        time_col(),
    )
    op.create_table(
        "network_amazon_load_balancers",
        key_col("arn"),
        text_col("name"),
        text_col("dns_name"),
        json_col("doc"),
        json_col("tags"),
        time_col(),
        sa.UniqueConstraint("name", name="uq_network_amazon_lb_name"),
        sa.UniqueConstraint("dns_name", name="uq_network_amazon_lb_dns_name"),
    )
    op.create_table(
        "network_amazon_target_groups",
        key_col("arn"),
        text_col("name"),
        json_col("doc"),
        json_col("tags"),
        time_col(),
        sa.UniqueConstraint("name", name="uq_network_amazon_target_group_name"),
    )
    op.create_table(
        "network_amazon_certificates",
        key_col("arn"),
        text_col("domain"),
        json_col("names", EMPTY_LIST),
        text_col("kind"),
        text_col("certificate_pem"),
        text_col("chain_pem", default=""),
        text_col("serial"),
        time_col("not_before", now=False),
        time_col("not_after", now=False),
        text_col("transparency", default="DISABLED"),
        text_col("idempotency", null=True),
        json_col("tags"),
        time_col(),
    )
    op.create_table(
        "network_amazon_zones",
        key_col("id"),
        text_col("name"),
        text_col("caller_reference"),
        text_col("comment", null=True),
        json_col("tags"),
        time_col(),
        sa.UniqueConstraint("caller_reference", name="uq_network_amazon_zone_reference"),
    )
    index("ix_network_amazon_zones_name", "network_amazon_zones", "name")
    op.create_table(
        "network_amazon_records",
        big_id(),
        text_col("zone_id"),
        text_col("name"),
        text_col("type"),
        sa.Column("ttl", sa.Integer(), nullable=True),
        json_col("values", EMPTY_LIST),
        sa.UniqueConstraint("zone_id", "name", "type", name="network_amazon_records_set"),
    )
    index("network_amazon_records_zone", "network_amazon_records", "zone_id")
    op.create_table(
        "network_amazon_changes",
        key_col("id"),
        text_col("zone_id"),
        text_col("comment", null=True),
        time_col("submitted_at"),
    )
    index("ix_network_amazon_changes_zone_id", "network_amazon_changes", "zone_id")


def _google() -> None:
    op.create_table(
        "network_google_resources",
        big_id(),
        text_col("service"),
        text_col("project"),
        text_col("location"),
        text_col("collection"),
        text_col("parent", default="''"),
        text_col("name"),
        json_col("body"),
        sa.Column("version", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        time_col(),
        time_col("updated_at"),
        sa.UniqueConstraint(
            "service",
            "project",
            "location",
            "collection",
            "parent",
            "name",
            name="uq_network_google_resource",
        ),
    )
    index(
        "ix_network_google_resource_scope",
        "network_google_resources",
        "service",
        "project",
        "location",
        "collection",
    )
    op.create_table(
        "network_google_records",
        big_id(),
        text_col("project"),
        text_col("zone"),
        text_col("name"),
        text_col("type"),
        sa.Column("ttl", sa.Integer(), nullable=False),
        json_col("rrdatas", EMPTY_LIST),
        sa.UniqueConstraint("project", "zone", "name", "type", name="uq_network_google_record"),
    )
    index("ix_network_google_record_zone", "network_google_records", "project", "zone")
    op.create_table(
        "network_google_sealed",
        sa.Column("resource_id", sa.BigInteger(), primary_key=True),
        sa.Column("sealed", sa.LargeBinary(), nullable=False),
        sa.ForeignKeyConstraint(
            ["resource_id"], ["network_google_resources.id"], ondelete="CASCADE"
        ),
    )


def _azure() -> None:
    op.create_table(
        "network_azure_zones",
        key_col(),
        text_col("name"),
        text_col("subscription"),
        text_col("resource_group"),
        text_col("location"),
        text_col("zone_type", default="Public"),
        text_col("etag"),
        json_col("tags"),
        time_col(),
    )
    index("ix_network_azure_zones_scope", "network_azure_zones", "subscription", "resource_group")
    op.create_table(
        "network_azure_record_sets",
        sa.Column("zone", sa.String(), primary_key=True),
        sa.Column("relative", sa.String(), primary_key=True),
        sa.Column("record_type", sa.String(), primary_key=True),
        sa.Column("ttl", sa.BigInteger(), nullable=False),
        json_col("values"),
        json_col("metadata"),
        text_col("etag"),
        time_col(),
        sa.ForeignKeyConstraint(["zone"], ["network_azure_zones.key"], ondelete="CASCADE"),
    )
    op.create_table(
        "network_azure_api_services",
        key_col(),
        text_col("name"),
        text_col("subscription"),
        text_col("resource_group"),
        text_col("location"),
        json_col("sku"),
        json_col("properties"),
        text_col("etag"),
        json_col("tags"),
        time_col(),
    )
    index(
        "ix_network_azure_api_services_scope",
        "network_azure_api_services",
        "subscription",
        "resource_group",
    )
    op.create_table(
        "network_azure_apis",
        sa.Column("service", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), primary_key=True),
        text_col("name"),
        text_col("path"),
        json_col("properties"),
        text_col("etag"),
        time_col(),
        sa.ForeignKeyConstraint(
            ["service"], ["network_azure_api_services.key"], ondelete="CASCADE"
        ),
        sa.UniqueConstraint("service", "path", name="uq_network_azure_apis_service_path"),
    )
    op.create_table(
        "network_azure_api_operations",
        sa.Column("service", sa.String(), primary_key=True),
        sa.Column("api", sa.String(), primary_key=True),
        sa.Column("key", sa.String(), primary_key=True),
        text_col("name"),
        text_col("method"),
        text_col("url_template"),
        json_col("properties"),
        text_col("etag"),
        time_col(),
        sa.ForeignKeyConstraint(
            ["service", "api"],
            ["network_azure_apis.service", "network_azure_apis.key"],
            ondelete="CASCADE",
        ),
    )
    op.create_table(
        "network_azure_gateways",
        key_col(),
        text_col("name"),
        text_col("subscription"),
        text_col("resource_group"),
        text_col("location"),
        json_col("sku"),
        json_col("properties"),
        sa.Column("running", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        text_col("etag"),
        json_col("tags"),
        time_col(),
    )
    index(
        "ix_network_azure_gateways_scope",
        "network_azure_gateways",
        "subscription",
        "resource_group",
    )
    op.create_table(
        "network_azure_cert_orders",
        key_col(),
        text_col("name"),
        text_col("subscription"),
        text_col("resource_group"),
        text_col("location"),
        json_col("names", EMPTY_LIST),
        json_col("properties"),
        text_col("serial", default=""),
        time_col("not_after", null=True, now=False),
        text_col("etag"),
        json_col("tags"),
        time_col(),
    )
    index(
        "ix_network_azure_cert_orders_scope",
        "network_azure_cert_orders",
        "subscription",
        "resource_group",
    )
    op.create_table(
        "network_azure_authority",
        key_col("id"),
        text_col("cert_pem"),
        sa.Column("key_enc", sa.LargeBinary(), nullable=False),
        time_col(),
    )


def _oracle() -> None:
    op.create_table(
        "network_oracle_gateways",
        key_col("id"),
        text_col("tenancy"),
        json_col("doc"),
        time_col(),
    )
    index("ix_network_oracle_gateways_tenancy", "network_oracle_gateways", "tenancy")
    op.create_table(
        "network_oracle_deployments",
        key_col("id"),
        text_col("tenancy"),
        text_col("gateway_id"),
        json_col("doc"),
        time_col(),
    )
    index("ix_network_oracle_deployments_tenancy", "network_oracle_deployments", "tenancy")
    index("ix_network_oracle_deployments_gateway_id", "network_oracle_deployments", "gateway_id")
    op.create_table(
        "network_oracle_balancers",
        key_col("id"),
        text_col("tenancy"),
        text_col("name"),
        json_col("doc"),
        time_col(),
        sa.UniqueConstraint("tenancy", "name", name="uq_network_oracle_balancer_name"),
    )
    index("ix_network_oracle_balancers_tenancy", "network_oracle_balancers", "tenancy")
    op.create_table(
        "network_oracle_zones",
        key_col("id"),
        text_col("tenancy"),
        text_col("name"),
        sa.Column("serial", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        json_col("doc"),
        time_col(),
        sa.UniqueConstraint("name", name="uq_network_oracle_zone_name"),
    )
    index("ix_network_oracle_zones_tenancy", "network_oracle_zones", "tenancy")
    index("ix_network_oracle_zones_name", "network_oracle_zones", "name")
    op.create_table(
        "network_oracle_records",
        big_id(),
        text_col("zone_id"),
        text_col("domain"),
        text_col("rtype"),
        sa.Column("ttl", sa.Integer(), nullable=False),
        json_col("rdata", EMPTY_LIST),
        text_col("record_hash"),
        text_col("rrset_version"),
        sa.UniqueConstraint("zone_id", "domain", "rtype", name="uq_network_oracle_record"),
    )
    index("ix_network_oracle_records_zone_id", "network_oracle_records", "zone_id")
    op.create_table(
        "network_oracle_certificates",
        key_col("id"),
        text_col("tenancy"),
        text_col("name"),
        json_col("doc"),
        json_col("secret"),
        time_col(),
        sa.UniqueConstraint("tenancy", "name", name="uq_network_oracle_cert_name"),
    )
    index("ix_network_oracle_certificates_tenancy", "network_oracle_certificates", "tenancy")
    op.create_table(
        "network_oracle_work",
        key_col("id"),
        text_col("tenancy"),
        text_col("operation"),
        text_col("resource_id"),
        text_col("status"),
        json_col("doc"),
        time_col(),
    )
    index("ix_network_oracle_work_tenancy", "network_oracle_work", "tenancy")
    index("ix_network_oracle_work_resource_id", "network_oracle_work", "resource_id")


def downgrade() -> None:
    for table in (
        "network_acme_accounts",
        "network_oracle_work",
        "network_oracle_certificates",
        "network_oracle_records",
        "network_oracle_zones",
        "network_oracle_balancers",
        "network_oracle_deployments",
        "network_oracle_gateways",
        "network_azure_authority",
        "network_azure_cert_orders",
        "network_azure_gateways",
        "network_azure_api_operations",
        "network_azure_apis",
        "network_azure_api_services",
        "network_azure_record_sets",
        "network_azure_zones",
        "network_google_sealed",
        "network_google_records",
        "network_google_resources",
        "network_amazon_changes",
        "network_amazon_records",
        "network_amazon_zones",
        "network_amazon_certificates",
        "network_amazon_target_groups",
        "network_amazon_load_balancers",
        "network_amazon_apis",
    ):
        op.drop_table(table)
    op.drop_column("cloud_keys", "network_prefix")
