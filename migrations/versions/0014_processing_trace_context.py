"""Retain trusted W3C parent context across durable task delivery."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Add nullable context while preserving preexisting tasks and their inputs."""
    op.add_column("tm_processing_jobs", sa.Column("trace_context", sa.JSON(), nullable=True))


def downgrade() -> None:
    """Keep retained task context until an explicit operator-approved rollback."""
    raise RuntimeError("Export retained processing jobs before an operator-approved downgrade.")
