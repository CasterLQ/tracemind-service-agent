"""Add accounts, revocable sessions and security audit records."""
import sqlalchemy as sa
from alembic import op

revision="0012"
down_revision="0011"
branch_labels=None
depends_on=None

def upgrade() -> None:
    """Create fixed auth schemas without changing existing resource ownership."""
    metadata=sa.MetaData()
    accounts=sa.Table("tm_accounts",metadata,
        sa.Column("user_id",sa.String(128),primary_key=True),sa.Column("password_hash",sa.String(256),nullable=False),
        sa.Column("enabled",sa.Boolean(),nullable=False),sa.Column("credential_version",sa.Integer(),nullable=False),
        sa.Column("failed_attempts",sa.Integer(),nullable=False),sa.Column("locked_until",sa.DateTime()),
        sa.Column("updated_at",sa.DateTime(),nullable=False))
    sessions=sa.Table("tm_auth_sessions",metadata,
        sa.Column("token_digest",sa.String(64),primary_key=True),
        sa.Column("user_id",sa.String(128),sa.ForeignKey("tm_accounts.user_id"),nullable=False,index=True),
        sa.Column("credential_version",sa.Integer(),nullable=False),sa.Column("expires_at",sa.DateTime(),nullable=False,index=True),
        sa.Column("created_at",sa.DateTime(),nullable=False))
    audit=sa.Table("tm_security_audit",metadata,
        sa.Column("audit_id",sa.String(32),primary_key=True),sa.Column("actor_id",sa.String(128),nullable=False,index=True),
        sa.Column("action",sa.String(40),nullable=False,index=True),sa.Column("resource_id",sa.String(128),nullable=False,index=True),
        sa.Column("details",sa.JSON(),nullable=False),sa.Column("created_at",sa.DateTime(),nullable=False))
    for table in (accounts,sessions,audit):
        table.create(op.get_bind(),checkfirst=True)

def downgrade() -> None:
    """Require explicit export and credential revocation before losing audit."""
    raise RuntimeError("Export audit and revoke sessions before an operator-approved downgrade.")
