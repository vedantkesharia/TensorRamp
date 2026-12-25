"""Local execution leases and worker inventory."""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "workers", sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("gpu_memory_mb", sa.Integer, nullable=False),
        sa.Column("simulated", sa.Boolean, nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("gpu_memory_mb >= 0", name="worker_memory_nonnegative"),
    )
    op.add_column("training_jobs", sa.Column("lease_token", sa.BigInteger, server_default="0", nullable=False))
    op.add_column("training_jobs", sa.Column("lease_worker_id", sa.String(36), sa.ForeignKey("workers.id")))
    op.add_column("training_jobs", sa.Column("lease_expires_at", sa.DateTime(timezone=True)))
    op.add_column("execution_attempts", sa.Column("fencing_token", sa.BigInteger))
    op.add_column("execution_attempts", sa.Column("worker_id", sa.String(36), sa.ForeignKey("workers.id")))
    op.create_unique_constraint("attempt_job_token_unique", "execution_attempts", ["job_id", "fencing_token"])


def downgrade():
    op.drop_constraint("attempt_job_token_unique", "execution_attempts", type_="unique")
    op.drop_column("execution_attempts", "worker_id")
    op.drop_column("execution_attempts", "fencing_token")
    op.drop_column("training_jobs", "lease_expires_at")
    op.drop_column("training_jobs", "lease_worker_id")
    op.drop_column("training_jobs", "lease_token")
    op.drop_table("workers")
