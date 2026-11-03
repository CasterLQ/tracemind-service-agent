"""${message}."""

from alembic import op
import sqlalchemy as sa

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = None
depends_on = None


def upgrade():
    """Apply schema changes."""
    ${upgrades if upgrades else "pass"}


def downgrade():
    """Reverse schema changes."""
    ${downgrades if downgrades else "pass"}
