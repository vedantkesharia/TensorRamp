"""Persistent logical tenant quotas, estimated budget and scheduling events."""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("tenant_quotas",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("max_jobs", sa.Integer(), nullable=False),
        sa.Column("max_cpu_millicores", sa.BigInteger(), nullable=False),
        sa.Column("max_ram_bytes", sa.BigInteger(), nullable=False),
        sa.Column("max_gpus", sa.Integer(), nullable=False),
        sa.Column("max_vram_bytes", sa.BigInteger(), nullable=False),
        sa.Column("budget_microusd", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("max_jobs > 0 AND max_cpu_millicores >= 0 AND max_ram_bytes >= 0 AND max_gpus >= 0 AND max_vram_bytes >= 0 AND budget_microusd >= 0", name="tenant_quota_limits"))
    for table in ("supervised_jobs", "resource_reservations"):
        op.add_column(table, sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenant_quotas.id")))
        op.add_column(table, sa.Column("estimated_cost_microusd", sa.BigInteger(), server_default="0", nullable=False))
    op.add_column("supervised_jobs", sa.Column("last_admission_reason", sa.String(64)))
    op.add_column("resource_reservations", sa.Column("committed_cost_microusd", sa.BigInteger(), server_default="0", nullable=False))
    op.create_check_constraint("reservation_cost_bounds", "resource_reservations", "estimated_cost_microusd >= 0 AND committed_cost_microusd >= 0 AND committed_cost_microusd <= estimated_cost_microusd")
    op.create_index("ix_resource_reservations_tenant_id", "resource_reservations", ["tenant_id"])
    op.create_table("scheduling_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False),
        sa.Column("reservation_id", sa.String(36), sa.ForeignKey("resource_reservations.id")),
        sa.Column("kind", sa.String(48), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False))
    op.create_index("ix_scheduling_events_job_id", "scheduling_events", ["job_id"])


def downgrade():
    op.drop_table("scheduling_events")
    op.drop_index("ix_resource_reservations_tenant_id", table_name="resource_reservations")
    op.drop_constraint("reservation_cost_bounds", "resource_reservations", type_="check")
    op.drop_column("resource_reservations", "committed_cost_microusd")
    op.drop_column("supervised_jobs", "last_admission_reason")
    for table in ("supervised_jobs", "resource_reservations"):
        op.drop_column(table, "estimated_cost_microusd")
        op.drop_column(table, "tenant_id")
    op.drop_table("tenant_quotas")
