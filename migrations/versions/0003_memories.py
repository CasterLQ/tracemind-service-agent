"""Add opt-in structured memory and durable per-turn consent versions."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None
OPTIONS = {
    "mysql_engine": "InnoDB",
    "mysql_charset": "utf8mb4",
    "mysql_collate": "utf8mb4_bin",
}


def upgrade():
    """Keep existing turns independent of newly introduced memory state."""
    with op.batch_alter_table("tm_turns") as batch:
        batch.add_column(
            sa.Column(
                "memory_configured",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch.add_column(
            sa.Column(
                "memory_active", sa.Boolean(), nullable=False, server_default=sa.false()
            )
        )
        batch.add_column(sa.Column("memory_version", sa.Integer()))
        batch.add_column(
            sa.Column("memory_reads", sa.Integer(), nullable=False, server_default="0")
        )
        batch.add_column(sa.Column("memory_refs", sa.JSON(), nullable=True))
    op.execute("UPDATE tm_turns SET memory_refs = '[]' WHERE memory_refs IS NULL")
    with op.batch_alter_table("tm_turns") as batch:
        batch.alter_column("memory_refs", existing_type=sa.JSON(), nullable=False)
    op.create_table(
        "tm_memory_settings",
        sa.Column("user_id", sa.String(128), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        **OPTIONS,
    )
    op.create_table(
        "tm_memories",
        sa.Column("memory_id", sa.String(32), primary_key=True),
        sa.Column("user_id", sa.String(128), nullable=False),
        sa.Column("type", sa.String(24), nullable=False),
        sa.Column("key", sa.String(32), nullable=False),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("normalized_value", sa.Text(), nullable=False),
        sa.Column("source_thread_id", sa.String(32)),
        sa.Column("source_message_id", sa.String(32)),
        sa.Column("source_excerpt", sa.Text(), nullable=False),
        sa.Column("source_hash", sa.String(64), nullable=False),
        sa.Column("sources", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime()),
        sa.UniqueConstraint("user_id", "type", "key", name="uq_tm_memory_key"),
        **OPTIONS,
    )
    op.create_index("ix_tm_memories_user_id", "tm_memories", ["user_id"])


def downgrade():
    """Remove only C3 schema when explicitly requested by an operator."""
    op.drop_table("tm_memories")
    op.drop_table("tm_memory_settings")
    with op.batch_alter_table("tm_turns") as batch:
        for name in (
            "memory_refs",
            "memory_reads",
            "memory_version",
            "memory_active",
            "memory_configured",
        ):
            batch.drop_column(name)
