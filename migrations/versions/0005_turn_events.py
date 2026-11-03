"""Persist bounded, content-free progress events."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    """Add only this project's per-turn journal."""
    op.create_table(
        "tm_turn_events",
        sa.Column(
            "turn_id",
            sa.String(32),
            sa.ForeignKey("tm_turns.turn_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("sequence", sa.Integer(), primary_key=True),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        mysql_engine="InnoDB",
        mysql_charset="utf8mb4",
        mysql_collate="utf8mb4_bin",
    )


def downgrade():
    """Remove only the progress journal."""
    op.drop_table("tm_turn_events")
