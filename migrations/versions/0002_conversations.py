"""Persist full messages and fenced idempotent turns."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.mysql import MEDIUMTEXT

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None
OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_bin",
}


def upgrade():
    """Extend existing ownership without inventing discarded historical messages."""
    with op.batch_alter_table("tm_conversations") as batch:
        batch.add_column(
            sa.Column("status", sa.String(16), nullable=False, server_default="active")
        )
        batch.add_column(
            sa.Column("version", sa.Integer(), nullable=False, server_default="1")
        )
        batch.add_column(
            sa.Column("next_sequence", sa.Integer(), nullable=False, server_default="1")
        )
        batch.add_column(sa.Column("active_turn_id", sa.String(32)))
        batch.add_column(sa.Column("updated_at", sa.DateTime(), nullable=True))
    op.execute(
        "UPDATE tm_conversations SET updated_at = created_at WHERE updated_at IS NULL"
    )
    with op.batch_alter_table("tm_conversations") as batch:
        batch.alter_column("updated_at", existing_type=sa.DateTime(), nullable=False)
    op.create_table(
        "tm_turns",
        sa.Column("turn_id", sa.String(32), primary_key=True),
        sa.Column(
            "thread_id",
            sa.String(32),
            sa.ForeignKey("tm_conversations.thread_id"),
            nullable=False,
        ),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("request_key", sa.String(32), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("fence", sa.String(32), nullable=False),
        sa.Column("deadline", sa.DateTime(), nullable=False),
        sa.Column("lease_until", sa.DateTime(), nullable=False),
        sa.Column("checkpoint_key", sa.String(80), nullable=False),
        sa.Column("response", sa.JSON()),
        sa.Column("evidence_versions", sa.JSON(), nullable=False),
        sa.Column("step_count", sa.Integer(), nullable=False),
        sa.Column("chat_calls", sa.Integer(), nullable=False),
        sa.Column("pending_calls", sa.Integer(), nullable=False),
        sa.Column("call_counts", sa.JSON(), nullable=False),
        sa.Column("tokens_in", sa.Integer()),
        sa.Column("tokens_out", sa.Integer()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("user_id", "request_key", name="uq_tm_request_key"),
        **OPTIONS,
    )
    for name in ("user_id", "thread_id"):
        op.create_index("ix_tm_turns_" + name, "tm_turns", [name])
    op.create_table(
        "tm_messages",
        sa.Column("message_id", sa.String(32), primary_key=True),
        sa.Column(
            "thread_id",
            sa.String(32),
            sa.ForeignKey("tm_conversations.thread_id"),
            nullable=False,
        ),
        sa.Column(
            "turn_id", sa.String(32), sa.ForeignKey("tm_turns.turn_id"), nullable=False
        ),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column(
            "content", sa.Text().with_variant(MEDIUMTEXT(), "mysql"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("turn_id", "role", name="uq_tm_turn_role"),
        sa.UniqueConstraint("thread_id", "sequence", name="uq_tm_message_sequence"),
        **OPTIONS,
    )
    for name in ("thread_id", "turn_id", "user_id"):
        op.create_index("ix_tm_messages_" + name, "tm_messages", [name])


def downgrade():
    """Remove only this migration's schema; never run during ordinary bootstrap."""
    op.drop_table("tm_messages")
    op.drop_table("tm_turns")
    with op.batch_alter_table("tm_conversations") as batch:
        for name in (
            "updated_at",
            "active_turn_id",
            "next_sequence",
            "version",
            "status",
        ):
            batch.drop_column(name)
