"""Bind version artifacts, reviews and releases without rewriting legacy IDs."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    """Keep legacy facts nullable and add only independently verifiable fields."""
    op.add_column(
        "tm_knowledge_bases", sa.Column("legacy_manifest", sa.JSON(), nullable=True)
    )
    op.add_column(
        "tm_documents", sa.Column("vector_target", sa.String(24), nullable=True)
    )
    for column in (
        sa.Column("manifest", sa.JSON(), nullable=True),
        sa.Column("manifest_hash", sa.String(64), nullable=True),
        sa.Column(
            "manifest_revision", sa.Integer(), nullable=False, server_default="0"
        ),
        sa.Column("review_manifest_hash", sa.String(64), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(), nullable=True),
    ):
        op.add_column("tm_knowledge_versions", column)
    for column in (
        sa.Column("manifest_hash", sa.String(64), nullable=True),
        sa.Column("expected_current", sa.String(32), nullable=True),
        sa.Column("review", sa.JSON(), nullable=True),
    ):
        op.add_column("tm_knowledge_releases", column)


def downgrade():
    """Retain release evidence until an explicit operator-approved migration."""
    raise RuntimeError(
        "Retain manifests and release evidence; use a compatible reader for rollback."
    )
