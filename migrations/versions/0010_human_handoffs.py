"""Add explicit human control and consented case records."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Freeze this schema and preserve existing personal conversation behavior."""
    bind = op.get_bind()
    for table, column in (
        ("tm_conversations", sa.Column("control_mode", sa.String(16), nullable=False, server_default="ai")),
        ("tm_knowledge_members", sa.Column("can_handle", sa.Boolean(), nullable=False, server_default="0")),
    ):
        if column.name not in {c["name"] for c in sa.inspect(bind).get_columns(table)}:
            op.add_column(table, column)
    metadata = sa.MetaData()
    sa.Table("tm_conversations", metadata, sa.Column("thread_id", sa.String(32), primary_key=True))
    sa.Table("tm_knowledge_bases", metadata, sa.Column("knowledge_base_id", sa.String(32), primary_key=True))
    cases = sa.Table("tm_handoffs", metadata,
        sa.Column("case_id", sa.String(32), primary_key=True),
        sa.Column("thread_id", sa.String(32), sa.ForeignKey("tm_conversations.thread_id"), nullable=False, unique=True),
        sa.Column("knowledge_base_id", sa.String(32), sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"), nullable=False, index=True),
        sa.Column("requester_id", sa.String(128), nullable=False),
        sa.Column("assignee_id", sa.String(128)),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("summary", sa.JSON(), nullable=False),
        sa.Column("lease_until", sa.DateTime()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False))
    events = sa.Table("tm_handoff_events", metadata,
        sa.Column("event_id", sa.String(32), primary_key=True),
        sa.Column("case_id", sa.String(32), sa.ForeignKey("tm_handoffs.case_id"), nullable=False, index=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("request_key", sa.String(32), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("case_id", "request_key", name="uq_tm_handoff_request"))
    cases.create(bind, checkfirst=True)
    events.create(bind, checkfirst=True)


def downgrade() -> None:
    """Preserve human replies and ownership rather than silently losing data."""
    raise RuntimeError("Archive handoffs and restore AI ownership before operator-approved rollback.")
