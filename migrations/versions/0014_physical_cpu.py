"""Explicit local CPU pools and durable container identity."""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("local_cpu_pools",
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_inventories.worker_id"), primary_key=True),
        sa.Column("daemon_id", sa.String(128), nullable=False, unique=True),
        sa.Column("socket", sa.String(), nullable=False),
        sa.Column("detected_cpu_millicores", sa.Integer(), nullable=False),
        sa.Column("detected_ram_bytes", sa.BigInteger(), nullable=False))
    op.add_column("supervisor_groups", sa.Column("cpu_worker_id", sa.String(36), sa.ForeignKey("local_cpu_pools.worker_id")))
    op.add_column("supervised_jobs", sa.Column("cpu_request", sa.JSON()))
    op.add_column("resource_reservations", sa.Column("runtime_state", sa.String(16)))
    op.add_column("resource_reservations", sa.Column("container_id", sa.String(64), unique=True))
    op.create_check_constraint("reservation_runtime_state", "resource_reservations",
        "runtime_state IS NULL OR runtime_state IN ('pending','created','reclaiming','quarantined','terminated')")


def downgrade():
    op.drop_constraint("reservation_runtime_state", "resource_reservations", type_="check")
    op.drop_column("resource_reservations", "container_id")
    op.drop_column("resource_reservations", "runtime_state")
    op.drop_column("supervised_jobs", "cpu_request")
    op.drop_column("supervisor_groups", "cpu_worker_id")
    op.drop_table("local_cpu_pools")
