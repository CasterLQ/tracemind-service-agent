"""Add isolated service assistant business records."""

from alembic import op

from retrieval_graph.support.models import (
    ActionRow,
    DeviceRow,
    EventRow,
    RunRow,
    TicketRow,
)

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create only the new project business tables."""
    for model in (DeviceRow, RunRow, ActionRow, TicketRow, EventRow):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    """Remove the added tables only when explicitly requested by an operator."""
    for model in (EventRow, TicketRow, ActionRow, RunRow, DeviceRow):
        model.__table__.drop(op.get_bind(), checkfirst=True)
