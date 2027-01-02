"""cloud monitor: log groups, entries, metrics, points, alarms, history and stored items

Revision ID: d93a5e7c1b48
Revises: c8f40b6e2d15
Create Date: 2027-01-01

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d93a5e7c1b48"
down_revision: str | Sequence[str] | None = "c8f40b6e2d15"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _identity() -> sa.Column[int]:
    return sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True)


def _stamps() -> list[sa.Column[object]]:
    return [
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.add_column("cloud_keys", sa.Column("monitor_prefix", sa.String(), nullable=True))
    op.create_table(
        "cloud_log_groups",
        _identity(),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("retention_days", sa.Integer(), nullable=True),
        *_stamps(),
        sa.UniqueConstraint("cloud", "scope", "name"),
    )
    op.create_table(
        "cloud_log_streams",
        _identity(),
        sa.Column(
            "group_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_log_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("group_id", "name"),
    )
    op.create_index("cloud_log_streams_group", "cloud_log_streams", ["group_id"])
    op.create_table(
        "cloud_log_entries",
        _identity(),
        sa.Column(
            "group_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_log_groups.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "stream_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_log_streams.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "received_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "fields",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("severity", sa.String(), nullable=True),
        sa.Column("insert_id", sa.String(), nullable=True),
    )
    op.create_index("cloud_log_entries_group_at", "cloud_log_entries", ["group_id", "at", "id"])
    op.create_index("cloud_log_entries_stream", "cloud_log_entries", ["stream_id"])
    op.create_table(
        "cloud_metrics",
        _identity(),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("namespace", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "labels",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("labels_hash", sa.String(64), nullable=False),
        sa.Column("unit", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("kind", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.UniqueConstraint("cloud", "scope", "namespace", "name", "labels_hash"),
    )
    op.create_table(
        "cloud_points",
        _identity(),
        sa.Column(
            "metric_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_metrics.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("period", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("count", sa.Integer(), nullable=False),
        sa.Column("sum", sa.Double(), nullable=False),
        sa.Column("min", sa.Double(), nullable=False),
        sa.Column("max", sa.Double(), nullable=False),
        sa.Column("values", postgresql.JSONB(), nullable=True),
    )
    op.create_index("cloud_points_metric_at", "cloud_points", ["metric_id", "at"])
    op.create_table(
        "cloud_alarms",
        _identity(),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("changed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("evaluate_at", sa.DateTime(timezone=True), nullable=False),
        *_stamps(),
        sa.UniqueConstraint("cloud", "scope", "name"),
    )
    op.create_index("cloud_alarms_evaluate_at", "cloud_alarms", ["evaluate_at"])
    op.create_table(
        "cloud_alarm_history",
        _identity(),
        sa.Column(
            "alarm_id",
            sa.BigInteger(),
            sa.ForeignKey("cloud_alarms.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("from_state", sa.String(), nullable=False),
        sa.Column("to_state", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column(
            "actions",
            postgresql.JSONB(),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
    )
    op.create_index("cloud_alarm_history_alarm", "cloud_alarm_history", ["alarm_id"])
    op.create_table(
        "cloud_monitor_items",
        _identity(),
        sa.Column("cloud", sa.String(), nullable=False),
        sa.Column("scope", sa.String(), server_default=sa.text("''"), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        *_stamps(),
        sa.UniqueConstraint("cloud", "scope", "kind", "name"),
    )


def downgrade() -> None:
    op.drop_table("cloud_monitor_items")
    op.drop_index("cloud_alarm_history_alarm", table_name="cloud_alarm_history")
    op.drop_table("cloud_alarm_history")
    op.drop_index("cloud_alarms_evaluate_at", table_name="cloud_alarms")
    op.drop_table("cloud_alarms")
    op.drop_index("cloud_points_metric_at", table_name="cloud_points")
    op.drop_table("cloud_points")
    op.drop_table("cloud_metrics")
    op.drop_index("cloud_log_entries_stream", table_name="cloud_log_entries")
    op.drop_index("cloud_log_entries_group_at", table_name="cloud_log_entries")
    op.drop_table("cloud_log_entries")
    op.drop_index("cloud_log_streams_group", table_name="cloud_log_streams")
    op.drop_table("cloud_log_streams")
    op.drop_table("cloud_log_groups")
    op.drop_column("cloud_keys", "monitor_prefix")
