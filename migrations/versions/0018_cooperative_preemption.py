"""Durable cooperative CPU preemption and separate attempt accounting."""
from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("training_jobs", sa.Column("execution_failures", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("supervised_jobs", sa.Column("preemptions_completed", sa.Integer(), nullable=False, server_default="0"))
    op.create_check_constraint("job_execution_failures_nonnegative", "training_jobs", "execution_failures >= 0")
    op.create_check_constraint("job_preemption_limit", "supervised_jobs", "preemptions_completed BETWEEN 0 AND 1")
    op.add_column("scheduling_pools", sa.Column("preemption_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("supervisor_groups", sa.Column("preemption_capable", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table("preemption_requests",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("victim_job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False),
        sa.Column("requester_job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False),
        sa.Column("attempt_id", sa.String(36), sa.ForeignKey("execution_attempts.id"), nullable=False, unique=True),
        sa.Column("reservation_id", sa.String(36), sa.ForeignKey("resource_reservations.id"), nullable=False),
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_inventories.worker_id"), nullable=False),
        sa.Column("launch_id", sa.String(36), nullable=False),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False),
        sa.Column("policy_version", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(24), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("checkpoint_id", sa.String(36), sa.ForeignKey("managed_checkpoints.id")),
        sa.Column("checkpoint_accepted_at", sa.DateTime(timezone=True)),
        sa.Column("termination_confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("reason", sa.String(64)),
        sa.Column("decision", sa.JSON(), nullable=False),
        sa.CheckConstraint("state IN ('requested','stopping','termination_confirmed','completed','cancelled','failed')", name="preemption_request_state"),
        sa.CheckConstraint("victim_job_id <> requester_job_id AND deadline_at > requested_at AND fencing_token > 0", name="preemption_request_identity"),
        sa.CheckConstraint("state NOT IN ('stopping','termination_confirmed','completed') OR (checkpoint_id IS NOT NULL AND checkpoint_accepted_at IS NOT NULL)", name="preemption_checkpoint_required"),
        sa.CheckConstraint("state NOT IN ('termination_confirmed','completed') OR termination_confirmed_at IS NOT NULL", name="preemption_termination_required"))
    op.create_index("one_active_pool_preemption", "preemption_requests", ["worker_id"], unique=True,
        postgresql_where=sa.text("state IN ('requested','stopping','termination_confirmed')"))
    op.create_index("ix_preemption_requests_victim_job_id", "preemption_requests", ["victim_job_id"])
    # Backfill after DDL because existing deferred job guards queue trigger events.
    op.execute("UPDATE training_jobs j SET execution_failures=(SELECT count(*) FROM execution_attempts a WHERE a.job_id=j.id AND a.state='expired') WHERE EXISTS (SELECT 1 FROM execution_attempts a WHERE a.job_id=j.id AND a.state='expired')")


def downgrade():
    op.drop_table("preemption_requests")
    op.drop_column("supervisor_groups", "preemption_capable")
    op.drop_column("scheduling_pools", "preemption_enabled")
    op.drop_constraint("job_preemption_limit", "supervised_jobs", type_="check")
    op.drop_constraint("job_execution_failures_nonnegative", "training_jobs", type_="check")
    op.drop_column("supervised_jobs", "preemptions_completed")
    op.drop_column("training_jobs", "execution_failures")
