"""Add version-bound immutable graph snapshots and structural reports."""

import sqlalchemy as sa
from alembic import op

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    """Create graph tables without rewriting historical version manifests."""
    op.create_table(
        "tm_graph_snapshots",
        sa.Column("snapshot_id", sa.String(32), primary_key=True),
        sa.Column(
            "knowledge_base_id",
            sa.String(32),
            sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"),
            nullable=False,
        ),
        sa.Column(
            "version_id",
            sa.String(32),
            sa.ForeignKey("tm_knowledge_versions.version_id"),
            nullable=False,
        ),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("profile", sa.JSON(), nullable=False),
        sa.Column("unit_ids", sa.JSON(), nullable=False),
        sa.Column("entity_count", sa.Integer(), nullable=False),
        sa.Column("assertion_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    for column in ("knowledge_base_id", "version_id"):
        op.create_index(
            "ix_tm_graph_snapshots_" + column, "tm_graph_snapshots", [column]
        )
    op.create_table(
        "tm_graph_entities",
        sa.Column(
            "snapshot_id",
            sa.String(32),
            sa.ForeignKey("tm_graph_snapshots.snapshot_id"),
            primary_key=True,
        ),
        sa.Column("entity_id", sa.String(32), primary_key=True),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("knowledge_model", sa.String(128), nullable=False),
        sa.Column("knowledge_version", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    op.create_table(
        "tm_graph_assertions",
        sa.Column(
            "snapshot_id",
            sa.String(32),
            sa.ForeignKey("tm_graph_snapshots.snapshot_id"),
            primary_key=True,
        ),
        sa.Column("assertion_id", sa.String(32), primary_key=True),
        sa.Column("predicate", sa.String(32), nullable=False),
        sa.Column("knowledge_model", sa.String(128), nullable=False),
        sa.Column("knowledge_version", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )
    for table, field in (
        ("tm_graph_entities", "entity_type"),
        ("tm_graph_assertions", "predicate"),
    ):
        for column in (field, "knowledge_model"):
            op.create_index("ix_" + table + "_" + column, table, [column])
    op.create_table(
        "tm_graph_quality_reports",
        sa.Column("report_id", sa.String(32), primary_key=True),
        sa.Column(
            "snapshot_id",
            sa.String(32),
            sa.ForeignKey("tm_graph_snapshots.snapshot_id"),
            nullable=False,
            unique=True,
        ),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
    )


def downgrade():
    """Retain historical graph evidence during application rollback."""
    raise RuntimeError(
        "Retain published graph evidence and use a compatible reader for rollback"
    )
