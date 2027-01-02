"""compute: functions, containers, virtual machines, image registries and builds of the cloud
services

Revision ID: b4eaf63dc805
Revises: a3d9e52cb7f4
Create Date: 2027-01-01

One migration for the compute group. Each table is the one of its module in app/cloud/compute
(tables_*.py), with the same names, nullability and defaults. The key prefixes are columns of
cloud_keys,
each NULL by default, so a key made before this revision sees no name of the new services.

The down_revision names the revision the compute group was written after. Check it against the head
of the merged branch before applying.
"""

from collections.abc import Sequence
from typing import Any

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b4eaf63dc805"
down_revision: str | Sequence[str] | None = "a3d9e52cb7f4"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEY_PREFIXES = ("run_prefix", "function_prefix", "container_prefix", "vm_prefix", "registry_prefix")
TABLES = (
    "compute_ecs_clusters",
    "compute_ecs_task_defs",
    "compute_ecs_tasks",
    "compute_ecs_services",
    "compute_ec2_instances",
    "cloud_function_apps",
    "cloud_azure_functions",
    "cloud_function_secrets",
    "cloud_container_environments",
    "cloud_container_apps",
    "cloud_container_groups",
    "cloud_virtual_machines",
    "cloud_functions",
    "cloud_function_versions",
    "cloud_function_aliases",
    "cloud_build_projects",
    "cloud_builds",
    "cloud_layers",
    "cloud_layer_versions",
    "cloud_event_mappings",
    "cloud_function_urls",
    "cloud_google_gen1_functions",
    "cloud_google_gen1_runs",
    "cloud_google_triggers",
    "cloud_run_resources",
    "cloud_run_revisions",
    "cloud_run_operations",
    "cloud_google_functions",
    "cloud_google_builds",
    "cloud_operations",
    "cloud_function_uploads",
    "cloud_oci_container_instances",
    "cloud_oci_work_requests",
    "oracle_function_apps",
    "oracle_functions",
    "oracle_function_work",
    "registry_repositories",
    "registry_blobs",
    "registry_blob_links",
    "registry_manifests",
    "registry_tags",
    "registry_uploads",
    "registry_upload_chunks",
    "registry_tokens",
    "cloud_gce_instances",
    "cloud_gce_operations",
    "cloud_oci_compute_instances",
    "cloud_acr_registries",
)
TABLES = TABLES + (
    "cloud_azure_definitions",
    "cloud_azure_builds",
    "cloud_azure_build_logs",
    "cloud_oci_devops_projects",
    "cloud_oci_build_pipelines",
    "cloud_oci_build_stages",
    "cloud_acr_tasks",
    "cloud_acr_runs",
    "cloud_acr_run_logs",
    "cloud_event_invoke_configs",
    "cloud_async_events",
)


def _id() -> sa.Column[Any]:
    return sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True)


def _uid(name: str = "id") -> sa.Column[Any]:
    """A string key, the cloud's own id."""
    return sa.Column(name, sa.String(), primary_key=True)


def _ts(name: str, *, nullable: bool = False, now: bool = False) -> sa.Column[Any]:
    server = sa.func.now() if now else None
    return sa.Column(name, sa.DateTime(timezone=True), server_default=server, nullable=nullable)


def _json(name: str, default: str | None = None, *, nullable: bool = False) -> sa.Column[Any]:
    server = sa.text(f"'{default}'::jsonb") if default is not None else None
    return sa.Column(name, postgresql.JSONB(), server_default=server, nullable=nullable)


def _str(
    name: str, default: str | None = None, length: int | None = None, *, nullable: bool = False
) -> sa.Column[Any]:
    server = sa.text(f"'{default}'") if default is not None else None
    return sa.Column(name, sa.String(length), server_default=server, nullable=nullable)


def _int(
    name: str,
    default: str | None = None,
    kind: sa.types.TypeEngine[Any] | None = None,
    *,
    nullable: bool = False,
) -> sa.Column[Any]:
    server = sa.text(default) if default is not None else None
    return sa.Column(name, kind or sa.Integer(), server_default=server, nullable=nullable)


def _bool(name: str, default: str = "false") -> sa.Column[Any]:
    return sa.Column(name, sa.Boolean(), server_default=sa.text(default), nullable=False)


def _blob(name: str, *, nullable: bool = False, default: str | None = None) -> sa.Column[Any]:
    server = sa.text(default) if default is not None else None
    return sa.Column(name, sa.LargeBinary(), server_default=server, nullable=nullable)


def _fk(
    name: str,
    target: str,
    *,
    kind: sa.types.TypeEngine[Any] | None = None,
    index: bool = False,
    cascade: bool = True,
) -> sa.Column[Any]:
    ondelete = "CASCADE" if cascade else None
    return sa.Column(
        name,
        kind or sa.BigInteger(),
        sa.ForeignKey(target, ondelete=ondelete),
        nullable=False,
        index=index,
    )


def _text(name: str, default: str | None = None, *, nullable: bool = False) -> sa.Column[Any]:
    server = sa.text(f"'{default}'") if default is not None else None
    return sa.Column(name, sa.Text(), server_default=server, nullable=nullable)


def _ecs() -> None:
    op.create_table(
        "compute_ecs_clusters",
        _id(),
        _str("name"),
        _str("key_id"),
        _str("status", "ACTIVE"),
        _json("tags", "[]"),
        _ts("created_at", now=True),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "compute_ecs_task_defs",
        _id(),
        _str("family"),
        _int("revision"),
        _str("status", "ACTIVE"),
        _json("body"),
        _json("tags", "[]"),
        _str("key_id"),
        _ts("registered_at", now=True),
        _ts("deregistered_at", nullable=True),
        sa.UniqueConstraint("family", "revision"),
    )
    op.create_table(
        "compute_ecs_tasks",
        sa.Column("id", sa.String(32), primary_key=True),
        _str("cluster_name"),
        _str("task_def_arn"),
        _str("container_name"),
        _str("container_id"),
        _str("image"),
        _int("cpu_units"),
        _int("memory_mb"),
        _json("ports", "[]"),
        _json("overrides", "{}"),
        _str("started_by", ""),
        _str("group_name", ""),
        _str("key_id"),
        _str("client_token", nullable=True),
        _json("tags", "[]"),
        _str("desired", "RUNNING"),
        _str("last", "RUNNING"),
        _str("stop_code", nullable=True),
        _str("stop_reason", nullable=True),
        _int("exit_code", nullable=True),
        _text("log_tail", ""),
        _ts("created_at", now=True),
        _ts("started_at", nullable=True),
        _ts("stopped_at", nullable=True),
        sa.UniqueConstraint("cluster_name", "client_token"),
    )
    op.create_table(
        "compute_ecs_services",
        _id(),
        _str("cluster_name"),
        _str("name"),
        _str("status", "ACTIVE"),
        _int("desired"),
        _str("task_def_arn"),
        _json("tags", "[]"),
        _str("key_id"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("cluster_name", "name"),
    )
    op.create_table(
        "compute_ec2_instances",
        sa.Column("id", sa.String(19), primary_key=True),
        _str("reservation_id"),
        _str("key_id"),
        _str("image_id"),
        _str("instance_type"),
        _str("container_id"),
        _str("state", "pending"),
        _str("state_reason", nullable=True),
        _str("client_token", nullable=True),
        _json("tags", "[]"),
        _ts("launched_at", now=True),
        _ts("stopped_at", nullable=True),
        sa.UniqueConstraint("key_id", "client_token"),
    )


def _azure() -> None:
    op.create_table(
        "cloud_function_apps",
        _id(),
        _str("subscription_id", length=36),
        _str("resource_group", length=90),
        _str("resource_group_key", length=90),
        _str("name", length=60),
        _str("name_key", length=60),
        _str("location", length=64),
        _str("kind", length=64),
        _bool("https_only"),
        _str("state", "Running", length=16),
        _json("tags", "{}"),
        _text("settings_box", "", nullable=False),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("subscription_id", "resource_group_key", "name_key"),
    )
    op.create_table(
        "cloud_azure_functions",
        _id(),
        _fk("app_id", "cloud_function_apps.id", kind=sa.BigInteger(), index=True),
        _str("name", length=128),
        _str("name_key", length=128),
        _str("language", "", length=32),
        _bool("is_disabled"),
        _json("config", "{}"),
        _json("files", "{}"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("app_id", "name_key"),
    )
    op.create_table(
        "cloud_function_secrets",
        _id(),
        _fk("app_id", "cloud_function_apps.id", kind=sa.BigInteger(), index=True),
        _str("scope", length=160),
        _str("kind", length=20),
        _str("name", length=128),
        _text("value_box"),
        _ts("created_at", now=True),
        sa.UniqueConstraint("app_id", "scope", "kind", "name"),
    )
    op.create_table(
        "cloud_container_environments",
        _id(),
        _str("subscription_id", length=36),
        _str("resource_group", length=90),
        _str("resource_group_key", length=90),
        _str("name", length=60),
        _str("name_key", length=60),
        _str("location", length=64),
        _json("tags"),
        _json("body"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("subscription_id", "resource_group_key", "name_key"),
    )
    op.create_table(
        "cloud_container_apps",
        _id(),
        _str("subscription_id", length=36),
        _str("resource_group", length=90),
        _str("resource_group_key", length=90),
        _str("name", length=60),
        _str("name_key", length=60),
        _str("environment_key", length=300),
        _str("location", length=64),
        _json("tags"),
        _json("body"),
        sa.Column("secrets_box", sa.Text(), nullable=False),
        _json("host_ports"),
        _str("driver_name", length=80),
        _str("desired", length=16),
        _int("generation"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("subscription_id", "resource_group_key", "name_key"),
    )
    op.create_table(
        "cloud_container_groups",
        _id(),
        _str("subscription_id", length=36),
        _str("resource_group", length=90),
        _str("resource_group_key", length=90),
        _str("name", length=63),
        _str("name_key", length=63),
        _str("location", length=64),
        _json("tags"),
        _json("body"),
        sa.Column("secrets_box", sa.Text(), nullable=False),
        _json("host_ports"),
        _str("driver_name", length=80),
        _str("desired", length=16),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("subscription_id", "resource_group_key", "name_key"),
    )
    op.create_table(
        "cloud_virtual_machines",
        _id(),
        _str("subscription_id", length=36),
        _str("resource_group", length=90),
        _str("resource_group_key", length=90),
        _str("name", length=64),
        _str("name_key", length=64),
        _str("location", length=64),
        _str("size", length=64),
        _json("tags"),
        _json("body"),
        _json("host_ports"),
        _str("driver_name", length=80),
        _str("desired", length=16),
        _int("generation"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("subscription_id", "resource_group_key", "name_key"),
    )


def _lambda_and_builds() -> None:
    op.create_table(
        "cloud_functions",
        _id(),
        _str("name"),
        _json("config", "{}"),
        _blob("code", nullable=True),
        _str("code_sha256", ""),
        _int("code_size", "0", sa.BigInteger()),
        _str("revision", ""),
        _int("reserved", nullable=True),
        _json("tags", "{}"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "cloud_function_versions",
        _id(),
        _fk("function_id", "cloud_functions.id"),
        _int("number"),
        _json("config", "{}"),
        _blob("code", nullable=True),
        _str("code_sha256", ""),
        _int("code_size", "0", sa.BigInteger()),
        _str("description", ""),
        _ts("created_at", now=True),
        sa.UniqueConstraint("function_id", "number"),
    )
    op.create_table(
        "cloud_function_aliases",
        _id(),
        _fk("function_id", "cloud_functions.id"),
        _str("name"),
        _str("version"),
        _str("description", ""),
        _json("routing", "{}"),
        _str("revision", ""),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("function_id", "name"),
    )
    op.create_table(
        "cloud_build_projects",
        _id(),
        _str("name"),
        _json("config", "{}"),
        _json("tags", "{}"),
        _str("description", ""),
        _int("next_number", "1", sa.BigInteger()),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "cloud_builds",
        _id(),
        _str("build_id"),
        _fk("project_id", "cloud_build_projects.id"),
        _str("project_name"),
        _int("number", kind=sa.BigInteger()),
        _str("status"),
        _str("current_phase", "SUBMITTED"),
        _json("phases", "[]"),
        _json("config", "{}"),
        _text("logs", ""),
        _bool("stop_requested"),
        _str("idempotency_token", nullable=True),
        _str("initiator", ""),
        _ts("started_at", now=True),
        _ts("ended_at", nullable=True),
        sa.UniqueConstraint("build_id"),
        sa.UniqueConstraint("project_id", "idempotency_token"),
    )


def _lambda_extras() -> None:
    """Layers, event source mappings from queues, and function URLs. Each table is the one of
    tables_amazon_lambda.py."""
    op.create_table(
        "cloud_layers",
        _id(),
        _str("name"),
        _ts("created_at", now=True),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "cloud_layer_versions",
        _id(),
        _fk("layer_id", "cloud_layers.id"),
        _int("number"),
        _str("description", ""),
        _blob("code"),
        _str("code_sha256"),
        _int("code_size", None, sa.BigInteger()),
        _json("runtimes", "[]"),
        _json("architectures", "[]"),
        _str("license_info", ""),
        _bool("removed"),
        _ts("created_at", now=True),
        sa.UniqueConstraint("layer_id", "number"),
    )
    op.create_table(
        "cloud_event_mappings",
        _id(),
        _str("uuid"),
        _str("function_name"),
        _str("qualifier", ""),
        _str("source_arn"),
        _str("queue_name"),
        _json("config", "{}"),
        _bool("enabled", "true"),
        _str("state_reason", ""),
        _str("last_result", ""),
        _ts("last_modified", now=True),
        _ts("created_at", now=True),
        sa.UniqueConstraint("uuid"),
        sa.UniqueConstraint("source_arn", "function_name", "qualifier"),
    )
    op.create_table(
        "cloud_function_urls",
        _id(),
        _str("url_id"),
        _str("function_name"),
        _str("qualifier", ""),
        _str("auth_type"),
        _str("invoke_mode", "BUFFERED"),
        _json("cors", "{}"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("url_id"),
        sa.UniqueConstraint("function_name", "qualifier"),
    )


def _google_extras() -> None:
    """1st gen functions and Cloud Build triggers. Each table is the one of its module
    (tables_google_gen1.py, tables_google_triggers.py)."""
    op.create_table(
        "cloud_google_gen1_functions",
        _id(),
        _str("project"),
        _str("location"),
        _str("function_id"),
        _str("owner_prefix", ""),
        _str("state", "DEPLOYING"),
        _json("body"),
        _ts("create_time"),
        _ts("update_time"),
        _str("run_id", ""),
        sa.UniqueConstraint("project", "location", "function_id"),
    )
    op.create_table(
        "cloud_google_gen1_runs",
        _id(),
        _str("run_id"),
        _str("project"),
        _str("location"),
        _str("function_id"),
        _str("kind"),
        _str("status"),
        _text("data", ""),
        _text("result", ""),
        _str("message", ""),
        _ts("create_time"),
        _ts("finish_time", nullable=True),
        sa.UniqueConstraint("run_id"),
    )
    op.create_table(
        "cloud_google_triggers",
        _id(),
        _str("project"),
        _str("location"),
        _str("trigger_id"),
        _str("name", ""),
        _str("owner_prefix", ""),
        _bool("disabled"),
        _json("body"),
        _ts("create_time"),
        _ts("update_time"),
        sa.UniqueConstraint("project", "location", "trigger_id"),
    )


def _google() -> None:
    op.create_table(
        "cloud_run_resources",
        _id(),
        _str("kind"),
        _str("project"),
        _str("location"),
        _str("resource_id"),
        _str("uid"),
        _json("body"),
        _int("generation", "1", sa.BigInteger()),
        _str("etag"),
        _str("owner_prefix", ""),
        _str("latest_revision", ""),
        _ts("create_time"),
        _ts("update_time"),
        sa.UniqueConstraint("kind", "project", "location", "resource_id"),
    )
    op.create_table(
        "cloud_run_revisions",
        _id(),
        _str("kind"),
        _str("project"),
        _str("location"),
        _str("resource_id"),
        _str("revision_id"),
        _str("uid"),
        _int("number", kind=sa.BigInteger()),
        _json("body"),
        _json("extra"),
        _bool("running"),
        _str("container", ""),
        _int("host_port", nullable=True),
        _ts("create_time"),
        sa.UniqueConstraint("kind", "project", "location", "resource_id", "revision_id"),
    )
    op.create_index(
        "cloud_run_revisions_host_port", "cloud_run_revisions", ["host_port"], unique=True
    )
    op.create_table(
        "cloud_run_operations",
        _id(),
        _str("project"),
        _str("location"),
        _str("op_id"),
        _str("target"),
        _str("owner_prefix", ""),
        _json("body"),
        _ts("create_time"),
        sa.UniqueConstraint("project", "location", "op_id"),
    )
    op.create_table(
        "cloud_google_functions",
        _id(),
        _str("project"),
        _str("location"),
        _str("function_id"),
        _str("state"),
        _json("body"),
        _str("build_id", ""),
        _ts("create_time"),
        _ts("update_time"),
        sa.UniqueConstraint("project", "location", "function_id"),
    )
    op.create_table(
        "cloud_google_builds",
        _id(),
        _str("project"),
        _str("location", "global"),
        _str("build_id"),
        _str("status"),
        _str("function_id", ""),
        _str("owner_prefix", ""),
        _json("body"),
        _bool("cancel_requested"),
        _ts("create_time"),
        _ts("start_time", nullable=True),
        _ts("finish_time", nullable=True),
        _text("logs", ""),
        sa.UniqueConstraint("project", "location", "build_id"),
    )
    op.create_table(
        "cloud_operations",
        _id(),
        _str("api"),
        _str("name"),
        _bool("done"),
        _json("metadata_json"),
        _json("response", nullable=True),
        _json("error", nullable=True),
        _ts("create_time"),
        sa.UniqueConstraint("api", "name"),
    )
    op.create_table(
        "cloud_function_uploads",
        _uid("token"),
        _str("project"),
        _str("location"),
        _blob("data", nullable=True),
        _int("size", "0"),
        _ts("expires_at", nullable=True),
    )


def _oracle() -> None:
    op.create_table(
        "cloud_oci_container_instances",
        _uid("id"),
        _str("container_id"),
        _str("scope", ""),
        _str("display_name"),
        _str("compartment_id"),
        _str("availability_domain", ""),
        _str("shape"),
        _json("config", "{}"),
        _json("container", "{}"),
        _json("volumes", "[]"),
        _json("freeform_tags", "{}"),
        _json("defined_tags", "{}"),
        _str("lifecycle_state"),
        _str("lifecycle_details", ""),
        _str("driver_ref", nullable=True),
        _str("create_work", ""),
        _str("retry_token", nullable=True),
        _ts("retry_at", nullable=True),
        _ts("time_terminated", nullable=True),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("container_id"),
    )
    op.create_table(
        "cloud_oci_work_requests",
        _uid("id"),
        _str("scope", ""),
        _str("name", ""),
        _str("operation"),
        _str("compartment_id"),
        _str("status"),
        sa.Column("percent_complete", sa.Float(), server_default=sa.text("0"), nullable=False),
        _json("resources", "[]"),
        _json("logs", "[]"),
        _json("errors", "[]"),
        _ts("time_accepted"),
        _ts("time_started", nullable=True),
        _ts("time_finished", nullable=True),
    )
    op.create_table(
        "oracle_function_apps",
        _uid("id"),
        _str("compartment_id"),
        _str("display_name"),
        _str("lifecycle_state"),
        _json("body"),
        _ts("time_created"),
        _ts("time_updated"),
    )
    op.create_index(
        "ix_oracle_function_apps_compartment_id", "oracle_function_apps", ["compartment_id"]
    )
    op.create_index(
        "ix_oracle_function_apps_display_name", "oracle_function_apps", ["display_name"]
    )
    op.create_table(
        "oracle_functions",
        _uid("id"),
        _str("application_id"),
        _str("display_name"),
        _str("lifecycle_state"),
        _json("body"),
        _ts("time_created"),
        _ts("time_updated"),
        sa.ForeignKeyConstraint(["application_id"], ["oracle_function_apps.id"]),
    )
    op.create_index("ix_oracle_functions_application_id", "oracle_functions", ["application_id"])
    op.create_index("ix_oracle_functions_display_name", "oracle_functions", ["display_name"])
    op.create_table(
        "oracle_function_work",
        _uid("id"),
        _str("compartment_id"),
        _str("operation"),
        _str("resource_id"),
        _str("status"),
        _ts("time_accepted"),
        _ts("time_finished"),
    )
    op.create_index(
        "ix_oracle_function_work_compartment_id", "oracle_function_work", ["compartment_id"]
    )


def _registry() -> None:
    op.create_table(
        "registry_repositories",
        _id(),
        _str("name"),
        _text("cloud"),
        _text("key_id"),
        _json("config", "{}"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("name"),
    )
    op.create_table(
        "registry_blobs",
        _id(),
        _str("digest"),
        _int("size", kind=sa.BigInteger()),
        _blob("data"),
        sa.UniqueConstraint("digest"),
    )
    op.create_table(
        "registry_blob_links",
        _id(),
        _fk("repository_id", "registry_repositories.id"),
        _str("digest"),
        sa.UniqueConstraint("repository_id", "digest"),
    )
    op.create_table(
        "registry_manifests",
        _id(),
        _fk("repository_id", "registry_repositories.id"),
        _str("image", ""),
        _str("digest"),
        _str("media_type", ""),
        _blob("body"),
        _int("size", kind=sa.BigInteger()),
        _ts("pushed_at", now=True),
        sa.UniqueConstraint("repository_id", "image", "digest"),
    )
    op.create_table(
        "registry_tags",
        _id(),
        _fk("repository_id", "registry_repositories.id"),
        _str("image", ""),
        _str("tag"),
        _str("digest"),
        sa.UniqueConstraint("repository_id", "image", "tag"),
    )
    op.create_table(
        "registry_uploads",
        _uid("id"),
        _fk("repository_id", "registry_repositories.id"),
        _str("image", ""),
        sa.Column("size", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
    )
    op.create_table(
        "registry_upload_chunks",
        _id(),
        sa.Column(
            "upload_id",
            sa.String(),
            sa.ForeignKey("registry_uploads.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("first_byte", sa.BigInteger(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
    )
    op.create_table(
        "registry_tokens",
        _id(),
        _str("token_hash"),
        _text("key_id"),
        _text("cloud"),
        _text("prefix"),
        _text("actions"),
        _ts("expires_at"),
        sa.UniqueConstraint("token_hash"),
    )


def _vms_and_registries() -> None:
    op.create_table(
        "cloud_gce_instances",
        _id(),
        _str("project"),
        _str("zone"),
        _str("name"),
        _str("machine_type"),
        _str("status", "PROVISIONING"),
        _json("body", "{}"),
        _str("driver_name", nullable=True),
        _ts("created_at", now=True),
        sa.UniqueConstraint("project", "zone", "name", name="uq_cloud_gce_instances_name"),
    )
    op.create_table(
        "cloud_gce_operations",
        _uid("name"),
        _str("project"),
        _str("zone"),
        _str("operation_type"),
        _str("target_link", ""),
        _str("target_name", ""),
        _str("status", "DONE"),
        _ts("created_at", now=True),
    )
    op.create_table(
        "cloud_oci_compute_instances",
        _uid("id"),
        _str("scope", ""),
        _str("display_name"),
        _str("compartment_id"),
        _str("availability_domain", ""),
        _str("shape"),
        _str("image_id"),
        _json("config", "{}"),
        _json("freeform_tags", "{}"),
        _json("defined_tags", "{}"),
        _json("metadata", "{}"),
        _str("lifecycle_state"),
        _str("driver_name", nullable=True),
        _ts("time_created", now=True),
    )
    op.create_table(
        "cloud_acr_registries",
        _id(),
        _str("subscription_id"),
        _str("resource_group"),
        _str("resource_group_key"),
        _str("name"),
        _str("name_key"),
        _str("location"),
        _str("sku"),
        _json("tags", "{}"),
        _json("body", "{}"),
        _str("sealed_passwords"),
        _ts("created_at", now=True),
        sa.UniqueConstraint("name_key", name="uq_cloud_acr_registries_name_key"),
    )
    op.create_table(
        "cloud_acr_tasks",
        _id(),
        sa.Column(
            "registry_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_acr_registries.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        _str("name"),
        _str("name_key"),
        _str("location"),
        _json("body", "{}"),
        _str("status", "Enabled"),
        _ts("created_at", now=True),
        sa.UniqueConstraint("registry_id", "name_key", name="uq_cloud_acr_tasks_name"),
    )
    op.create_table(
        "cloud_acr_runs",
        _id(),
        sa.Column(
            "registry_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_acr_registries.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        _str("run_id"),
        _str("run_type"),
        sa.Column("status", sa.String(), nullable=False, index=True),
        _str("task_name", nullable=True),
        _json("body", "{}"),
        _bool("is_archive_enabled"),
        _bool("cancel_requested"),
        _str("error_message", ""),
        _int("timeout_s", "3600"),
        _ts("created_at", now=True),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
        sa.UniqueConstraint("run_id"),
    )
    op.create_table(
        "cloud_acr_run_logs",
        sa.Column(
            "run_pk",
            sa.BigInteger(),
            sa.ForeignKey("cloud_acr_runs.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        _str("content", ""),
        _int("line_count", "0"),
    )


def _azure_and_oci_devops() -> None:
    """Azure Pipelines builds and OCI DevOps objects, with the columns of tables_azure_pipelines.py
    and tables_oracle_devops.py."""
    op.create_table(
        "cloud_azure_definitions",
        _id(),
        _str("organization"),
        _str("project"),
        _str("name"),
        _int("revision", "1"),
        _json("body", "{}"),
        _int("build_count", "0"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("organization", "project", "name"),
    )
    op.create_table(
        "cloud_azure_builds",
        _id(),
        _str("organization"),
        _str("project"),
        _fk("definition_id", "cloud_azure_definitions.id", kind=sa.BigInteger(), index=True),
        _str("number"),
        _str("status", "notStarted"),
        _str("result", nullable=True),
        _json("body", "{}"),
        _json("timeline", "[]"),
        _bool("cancel_requested"),
        _str("key_id", ""),
        _ts("queued_at", now=True),
        _ts("started_at", nullable=True),
        _ts("finished_at", nullable=True),
    )
    op.create_table(
        "cloud_azure_build_logs",
        _id(),
        _fk("build_id", "cloud_azure_builds.id", kind=sa.BigInteger(), index=True),
        _int("log_id"),
        _text("content", ""),
        _int("line_count", "0"),
        _ts("created_at", now=True),
        sa.UniqueConstraint("build_id", "log_id"),
    )
    op.create_table(
        "cloud_oci_devops_projects",
        _uid("ocid"),
        _str("compartment_id"),
        _str("name"),
        _text("description", ""),
        _str("namespace", ""),
        _json("tags", "{}"),
        _json("defined_tags", "{}"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("compartment_id", "name"),
    )
    op.create_table(
        "cloud_oci_build_pipelines",
        _uid("ocid"),
        _fk("project_ocid", "cloud_oci_devops_projects.ocid", kind=sa.String(), index=True),
        _str("display_name"),
        _text("description", ""),
        _json("parameters", "[]"),
        _json("tags", "{}"),
        _json("defined_tags", "{}"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
    )
    op.create_table(
        "cloud_oci_build_stages",
        _uid("ocid"),
        _fk("pipeline_ocid", "cloud_oci_build_pipelines.ocid", kind=sa.String(), index=True),
        _str("display_name"),
        _text("description", ""),
        _str("stage_type", "BUILD"),
        _json("body", "{}"),
        _json("tags", "{}"),
        _json("defined_tags", "{}"),
        _ts("created_at", now=True),
        _ts("updated_at", now=True),
    )


def _async_calls() -> None:
    """Event invoke configs and the queue of asynchronous Lambda calls (tables_amazon_async.py)."""
    op.create_table(
        "cloud_event_invoke_configs",
        _id(),
        _text("function_name"),
        _text("qualifier"),
        sa.Column("max_retries", sa.Integer(), nullable=True),
        sa.Column("max_age_s", sa.Integer(), nullable=True),
        _text("on_success", nullable=True),
        _text("on_failure", nullable=True),
        _ts("updated_at", now=True),
        sa.UniqueConstraint("function_name", "qualifier", name="uq_cloud_event_invoke_configs"),
    )
    op.create_table(
        "cloud_async_events",
        sa.Column("id", sa.Text(), primary_key=True),
        _text("function_name"),
        _text("qualifier"),
        _text("version"),
        _blob("payload"),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        _ts("first_at"),
        _ts("run_at"),
    )
    op.create_index("ix_cloud_async_events_run_at", "cloud_async_events", ["run_at"])


def upgrade() -> None:
    for prefix in KEY_PREFIXES:
        op.add_column("cloud_keys", sa.Column(prefix, sa.String(), nullable=True))
    _ecs()
    _azure()
    _lambda_and_builds()
    _lambda_extras()
    _async_calls()
    _google()
    _google_extras()
    _oracle()
    _registry()
    _vms_and_registries()
    _azure_and_oci_devops()


def downgrade() -> None:
    for name in reversed(TABLES):
        op.drop_table(name)
    for prefix in reversed(KEY_PREFIXES):
        op.drop_column("cloud_keys", prefix)
