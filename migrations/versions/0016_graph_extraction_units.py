"""Add private graph extraction candidates without changing sealed knowledge versions."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tm_graph_extraction_units",
        sa.Column("unit_id", sa.String(32), primary_key=True),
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
        sa.Column("chunk_id", sa.String(32), nullable=False),
        sa.Column("actor", sa.String(128), nullable=False),
        sa.Column("actor_version", sa.Integer(), nullable=True),
        sa.Column("input_hash", sa.String(64), nullable=False),
        sa.Column("source", sa.JSON(), nullable=False),
        sa.Column("profile", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("http_calls", sa.Integer(), nullable=False),
        sa.Column("fence", sa.String(32), nullable=True),
        sa.Column("lease_until", sa.DateTime(), nullable=True),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("raw_output", sa.Text(), nullable=True),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("last_error", sa.String(64), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index(
        "ix_tm_graph_extraction_units_knowledge_base_id",
        "tm_graph_extraction_units",
        ["knowledge_base_id"],
    )
    op.create_index(
        "ix_tm_graph_extraction_units_version_id",
        "tm_graph_extraction_units",
        ["version_id"],
    )


def downgrade():
    raise RuntimeError(
        "Retain graph extraction evidence and use a compatible reader for rollback"
    )
