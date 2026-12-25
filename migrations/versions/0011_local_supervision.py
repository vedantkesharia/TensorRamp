"""Persist explicitly enrolled local supervisor jobs."""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "supervised_jobs",
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), primary_key=True),
        sa.Column("group_id", sa.String(36), nullable=False),
        sa.Column("retry_base_seconds", sa.Integer(), nullable=False),
        sa.Column("launch_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True),
                  server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("launch_id", sa.String(36)),
        sa.Column("launch_worker_id", sa.String(36)),
        sa.Column("launch_expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("retry_base_seconds >= 0 AND retry_base_seconds <= 3600", name="supervised_retry_base"),
        sa.CheckConstraint("launch_count >= 0", name="supervised_launch_count"),
    )
    op.create_index("ix_supervised_jobs_group_id", "supervised_jobs", ["group_id"])


def downgrade():
    op.drop_index("ix_supervised_jobs_group_id", table_name="supervised_jobs")
    op.drop_table("supervised_jobs")
