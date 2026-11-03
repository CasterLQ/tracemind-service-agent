"""Add immutable index manifests, release audits and explicit feedback."""
import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None

def upgrade() -> None:
    """Freeze the schema without changing existing index ownership."""
    bind=op.get_bind()
    for table,name in (("tm_conversations","index_namespace"),("tm_knowledge_bases","published_index")):
        if name not in {c["name"] for c in sa.inspect(bind).get_columns(table)}:
            op.add_column(table,sa.Column(name,sa.String(32),nullable=True))
    metadata=sa.MetaData()
    sa.Table("tm_knowledge_bases",metadata,sa.Column("knowledge_base_id",sa.String(32),primary_key=True))
    versions=sa.Table("tm_knowledge_versions",metadata,
        sa.Column("version_id",sa.String(32),primary_key=True),
        sa.Column("knowledge_base_id",sa.String(32),sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"),nullable=False,index=True),
        sa.Column("name",sa.String(120),nullable=False),
        sa.Column("sources",sa.JSON(),nullable=False),sa.Column("samples",sa.JSON(),nullable=False),
        sa.Column("check",sa.JSON(),nullable=False),sa.Column("review_note",sa.Text(),nullable=False),
        sa.Column("reviewer_id",sa.String(128)),sa.Column("created_at",sa.DateTime(),nullable=False))
    releases=sa.Table("tm_knowledge_releases",metadata,
        sa.Column("release_id",sa.String(32),primary_key=True),
        sa.Column("knowledge_base_id",sa.String(32),sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"),nullable=False,index=True),
        sa.Column("previous_id",sa.String(32)),sa.Column("target_id",sa.String(32),nullable=False),
        sa.Column("actor_id",sa.String(128),nullable=False),sa.Column("created_at",sa.DateTime(),nullable=False))
    feedback=sa.Table("tm_knowledge_feedback",metadata,
        sa.Column("feedback_id",sa.String(32),primary_key=True),
        sa.Column("knowledge_base_id",sa.String(32),sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"),nullable=False,index=True),
        sa.Column("user_id",sa.String(128),nullable=False),sa.Column("thread_id",sa.String(32),nullable=False),
        sa.Column("turn_id",sa.String(32),nullable=False),sa.Column("rating",sa.String(16),nullable=False),
        sa.Column("comment",sa.Text(),nullable=False),sa.Column("snapshot",sa.JSON(),nullable=False),
        sa.Column("resolution",sa.Text(),nullable=False),sa.Column("regression",sa.JSON(),nullable=False),
        sa.Column("created_at",sa.DateTime(),nullable=False),sa.UniqueConstraint("user_id","turn_id",name="uq_tm_feedback_turn"))
    for table in (versions,releases,feedback):
        table.create(bind,checkfirst=True)

def downgrade() -> None:
    """Preserve version-bound conversations and source retention."""
    raise RuntimeError("Archive releases and version-bound conversations before rollback.")
