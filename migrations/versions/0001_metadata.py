"""Create initial TraceMind metadata, chunks and conversation ownership."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None
TABLE_OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_bin",
}


def upgrade():
    """Create only project-prefixed tables in the configured dedicated database."""
    op.create_table(
        "tm_documents",
        sa.Column("document_id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("source_type", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("generation", sa.String(32), nullable=False),
        sa.Column("retired_generations", sa.JSON(), nullable=False),
        sa.Column("embedding_version", sa.String(24), nullable=False),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("lease_until", sa.DateTime()),
        sa.Column("last_error", sa.String(64)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "sha256", name="uq_tm_user_sha"),
        **TABLE_OPTIONS,
    )
    op.create_index("ix_tm_documents_user_id", "tm_documents", ["user_id"])
    op.create_index("ix_tm_documents_status", "tm_documents", ["status"])
    op.create_table(
        "tm_chunks",
        sa.Column("chunk_id", sa.String(32), primary_key=True),
        sa.Column(
            "document_id",
            sa.String(32),
            sa.ForeignKey("tm_documents.document_id"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("generation", sa.String(32), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("page_number", sa.Integer()),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("info", sa.JSON(), nullable=False),
        sa.Column("embedding_model_version", sa.String(24), nullable=False),
        **TABLE_OPTIONS,
    )
    op.create_index("ix_tm_chunks_document_id", "tm_chunks", ["document_id"])
    op.create_index("ix_tm_chunks_user_id", "tm_chunks", ["user_id"])
    op.create_table(
        "tm_conversations",
        sa.Column("thread_id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("runtime_id", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        **TABLE_OPTIONS,
    )
    op.create_index("ix_tm_conversations_user_id", "tm_conversations", ["user_id"])


def downgrade():
    """Remove only tables created by this migration; explicitly destructive."""
    op.drop_table("tm_conversations")
    op.drop_table("tm_chunks")
    op.drop_table("tm_documents")
