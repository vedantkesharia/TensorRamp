"""Execution-managed checkpoint ledger and authoritative pointer."""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "managed_checkpoints",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False),
        sa.Column("attempt_id", sa.String(36), sa.ForeignKey("execution_attempts.id"), nullable=False),
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("workers.id"), nullable=False),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False),
        sa.Column("parent_id", sa.String(36)),
        sa.Column("step", sa.Integer(), nullable=False),
        sa.Column("format_version", sa.String(1), nullable=False),
        sa.Column("metadata_sha256", sa.String(64), nullable=False),
        sa.Column("artifact_manifest", sa.JSON(), nullable=False),
        sa.Column("uri", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("id", "job_id", name="checkpoint_id_job_unique"),
        sa.UniqueConstraint("job_id", "step", name="checkpoint_job_step_unique"),
        sa.ForeignKeyConstraint(["parent_id", "job_id"], ["managed_checkpoints.id", "managed_checkpoints.job_id"], name="checkpoint_parent_job_fk"),
        sa.CheckConstraint("step >= 0", name="checkpoint_step_nonnegative"),
    )
    op.create_table(
        "latest_checkpoints",
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), primary_key=True),
        sa.Column("checkpoint_id", sa.String(36), nullable=False),
        sa.ForeignKeyConstraint(["checkpoint_id", "job_id"], ["managed_checkpoints.id", "managed_checkpoints.job_id"], name="latest_checkpoint_job_fk"),
    )


def downgrade():
    op.drop_table("latest_checkpoints")
    op.drop_table("managed_checkpoints")
