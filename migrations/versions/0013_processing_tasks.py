"""Add durable v2 offline jobs and processing artifacts."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Extend storage while retaining all legacy task and version fields."""
    metadata = sa.MetaData()
    sa.Table("tm_knowledge_bases", metadata, sa.Column("knowledge_base_id", sa.String(32), primary_key=True))
    jobs = sa.Table(
        "tm_processing_jobs", metadata,
        sa.Column("job_id", sa.String(32), primary_key=True),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("knowledge_base_id", sa.String(32), sa.ForeignKey("tm_knowledge_bases.knowledge_base_id"), nullable=False, index=True),
        sa.Column("submitted_by", sa.String(128), nullable=False),
        sa.Column("credential_version", sa.Integer()),
        sa.Column("request_key", sa.String(32), nullable=False),
        sa.Column("input_fingerprint", sa.String(64), nullable=False),
        sa.Column("input_data", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, index=True),
        sa.Column("stage", sa.String(24), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("fence", sa.String(32)),
        sa.Column("lease_until", sa.DateTime()),
        sa.Column("dispatch_after", sa.DateTime(), nullable=False, index=True),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("result_id", sa.String(32)),
        sa.Column("last_error", sa.String(48)),
        sa.Column("trace_id", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("submitted_by", "knowledge_base_id", "kind", "request_key", name="uq_tm_processing_request"),
    )
    artifacts = sa.Table(
        "tm_processing_artifacts", metadata,
        sa.Column("artifact_id", sa.String(32), primary_key=True),
        sa.Column("job_id", sa.String(32), sa.ForeignKey("tm_processing_jobs.job_id"), nullable=False, unique=True),
        sa.Column("input_fingerprint", sa.String(64), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    jobs.create(op.get_bind(), checkfirst=True)
    artifacts.create(op.get_bind(), checkfirst=True)


def downgrade() -> None:
    """Preserve durable tasks and retained preview results during rollback."""
    raise RuntimeError("Stop submissions and export retained processing jobs before an operator-approved downgrade.")
