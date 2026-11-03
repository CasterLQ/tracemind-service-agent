"""Add libraries, roles and durable originals without moving legacy documents."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import MEDIUMBLOB

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create only the three new tables; preserve existing user namespaces."""
    # Keep this schema frozen; future ORM changes must use a separate migration.
    metadata = sa.MetaData()
    libraries = sa.Table(
        "tm_knowledge_bases", metadata,
        sa.Column("knowledge_base_id", sa.String(32), primary_key=True),
        sa.Column("owner_id", sa.String(128), nullable=False, index=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("recipe", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    members = sa.Table(
        "tm_knowledge_members", metadata,
        sa.Column("knowledge_base_id", sa.String(32), sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"), primary_key=True),
        sa.Column("user_id", sa.String(128), primary_key=True),
        sa.Column("role", sa.String(16), nullable=False),
    )
    sources = sa.Table(
        "tm_knowledge_sources", metadata,
        sa.Column("source_id", sa.String(32), primary_key=True),
        sa.Column("knowledge_base_id", sa.String(32), sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"), nullable=False, index=True),
        sa.Column("uploaded_by", sa.String(128), nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content", sa.LargeBinary().with_variant(MEDIUMBLOB(), "mysql"), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("profile", sa.JSON(), nullable=False),
        sa.Column("job_id", sa.String(32), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("knowledge_base_id", "sha256", name="uq_tm_kb_source_sha"),
    )
    for table in (libraries, members, sources):
        table.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    """Require explicit archival before discarding retained original files."""
    raise RuntimeError("Archive library data before an operator-approved rollback.")
