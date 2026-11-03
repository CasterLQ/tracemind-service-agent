"""Freeze the execution policy on each durable turn."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    """Keep old turns on the original policy."""
    with op.batch_alter_table("tm_turns") as batch:
        batch.add_column(
            sa.Column(
                "execution_policy",
                sa.String(32),
                nullable=False,
                server_default="legacy",
            )
        )


def downgrade():
    """Remove only the policy snapshot column."""
    with op.batch_alter_table("tm_turns") as batch:
        batch.drop_column("execution_policy")
