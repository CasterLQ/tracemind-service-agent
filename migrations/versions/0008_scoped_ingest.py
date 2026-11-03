"""Persist knowledge applicability and immutable worker processing profiles."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable fields without guessing labels for existing user documents."""
    columns = {table: {column["name"] for column in sa.inspect(op.get_bind()).get_columns(table)} for table in ("tm_documents", "tm_ingest_jobs", "tm_support_devices")}
    for table, column in [("tm_documents", sa.Column("knowledge_model", sa.String(128), nullable=True)), ("tm_documents", sa.Column("knowledge_version", sa.String(64), nullable=True)), ("tm_ingest_jobs", sa.Column("ingest_profile", sa.JSON(), nullable=True)), ("tm_support_devices", sa.Column("knowledge_version", sa.String(64), nullable=True))]:
        if column.name not in columns[table]:
            op.add_column(table, column)
    indexes = {index["name"] for index in sa.inspect(op.get_bind()).get_indexes("tm_documents")}
    if "ix_tm_documents_knowledge_model" not in indexes:
        op.create_index("ix_tm_documents_knowledge_model", "tm_documents", ["knowledge_model"])


def downgrade() -> None:
    """Require an explicit operator migration to remove the new fields."""
    op.drop_column("tm_support_devices", "knowledge_version")
    op.drop_column("tm_ingest_jobs", "ingest_profile")
    op.drop_index("ix_tm_documents_knowledge_model", table_name="tm_documents")
    op.drop_column("tm_documents", "knowledge_version")
    op.drop_column("tm_documents", "knowledge_model")
