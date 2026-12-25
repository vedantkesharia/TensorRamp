"""Simulated resource inventory and exclusive reservations."""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("worker_inventories",
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("workers.id"), primary_key=True),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False))
    op.create_table("gpu_devices",
        sa.Column("id", sa.String(128), primary_key=True),
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_inventories.worker_id"), nullable=False))
    op.create_table("resource_reservations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False),
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_inventories.worker_id"), nullable=False),
        sa.Column("device_id", sa.String(128), sa.ForeignKey("gpu_devices.id")),
        sa.Column("launch_id", sa.String(36), nullable=False),
        sa.Column("attempt_id", sa.String(36), sa.ForeignKey("execution_attempts.id")),
        sa.Column("fencing_token", sa.BigInteger),
        sa.Column("cpu_millicores", sa.Integer, nullable=False),
        sa.Column("ram_bytes", sa.BigInteger, nullable=False),
        sa.Column("vram_bytes", sa.BigInteger, nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("reserved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("release_reason", sa.String(64)),
        sa.UniqueConstraint("launch_id", name="resource_launch_unique"),
        sa.CheckConstraint("state IN ('reserved','claimed','released')", name="resource_reservation_state"),
        sa.CheckConstraint("cpu_millicores > 0 AND ram_bytes >= 0 AND vram_bytes >= 0", name="reservation_nonnegative"),
        sa.CheckConstraint("(device_id IS NULL AND vram_bytes = 0) OR (device_id IS NOT NULL AND vram_bytes > 0)", name="reservation_device_memory"))
    for name, col in (("one_active_resource_job", "job_id"), ("one_active_exclusive_gpu", "device_id")):
        op.create_index(name, "resource_reservations", [col], unique=True,
                        postgresql_where=sa.text("state IN ('reserved', 'claimed')"))


def downgrade():
    op.drop_table("resource_reservations")
    op.drop_table("gpu_devices")
    op.drop_table("worker_inventories")
