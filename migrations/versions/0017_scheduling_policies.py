"""Persist pool policy, trusted priority and weighted tenant scheduling."""
from alembic import op
import sqlalchemy as sa

revision = "0017"
down_revision = "0016"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("scheduling_pools",
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_inventories.worker_id"), primary_key=True),
        sa.Column("ordering", sa.String(16), nullable=False),
        sa.Column("placement", sa.String(20), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("aging_seconds", sa.Integer(), nullable=False),
        sa.Column("starvation_seconds", sa.Integer(), nullable=False),
        sa.Column("window_seconds", sa.Integer(), nullable=False),
        sa.CheckConstraint("ordering IN ('fifo','priority','aging','fair_share') AND placement IN ('first_fit','best_fit','compatibility')", name="scheduler_policy_names"),
        sa.CheckConstraint("version > 0 AND aging_seconds > 0 AND starvation_seconds >= aging_seconds AND window_seconds > 0", name="scheduler_policy_settings"))
    op.add_column("supervisor_groups", sa.Column("scheduler_pool_id", sa.String(36), sa.ForeignKey("scheduling_pools.worker_id")))
    op.add_column("supervisor_groups", sa.Column("scheduler_poll_until", sa.DateTime(timezone=True)))
    op.create_index("ix_supervisor_groups_scheduler_pool_id", "supervisor_groups", ["scheduler_pool_id"])
    op.add_column("tenant_quotas", sa.Column("weight", sa.Integer(), nullable=False, server_default="1"))
    op.create_check_constraint("tenant_weight_range", "tenant_quotas", "weight BETWEEN 1 AND 100")
    op.add_column("supervised_jobs", sa.Column("base_priority", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("supervised_jobs", sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()))
    op.add_column("supervised_jobs", sa.Column("eligible_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()))
    op.execute("UPDATE supervised_jobs s SET submitted_at=j.created_at, eligible_at=j.created_at FROM training_jobs j WHERE j.id=s.job_id")
    op.add_column("supervised_jobs", sa.Column("deadline_at", sa.DateTime(timezone=True)))
    op.add_column("supervised_jobs", sa.Column("queued_age_us", sa.BigInteger(), nullable=False, server_default="0"))
    op.add_column("supervised_jobs", sa.Column("last_effective_priority", sa.Integer()))
    op.add_column("supervised_jobs", sa.Column("last_policy_version", sa.Integer()))
    op.create_check_constraint("scheduler_job_priority", "supervised_jobs", "base_priority BETWEEN 0 AND 100 AND queued_age_us >= 0 AND (last_effective_priority IS NULL OR last_effective_priority BETWEEN 0 AND 100)")
    op.create_index("ix_reservation_worker_time", "resource_reservations", ["worker_id", "reserved_at"])


def downgrade():
    op.drop_index("ix_reservation_worker_time", table_name="resource_reservations")
    op.drop_constraint("scheduler_job_priority", "supervised_jobs", type_="check")
    for name in ("last_policy_version", "last_effective_priority", "queued_age_us", "deadline_at", "eligible_at", "submitted_at", "base_priority"):
        op.drop_column("supervised_jobs", name)
    op.drop_constraint("tenant_weight_range", "tenant_quotas", type_="check")
    op.drop_column("tenant_quotas", "weight")
    op.drop_index("ix_supervisor_groups_scheduler_pool_id", table_name="supervisor_groups")
    op.drop_column("supervisor_groups", "scheduler_poll_until")
    op.drop_column("supervisor_groups", "scheduler_pool_id")
    op.drop_table("scheduling_pools")
