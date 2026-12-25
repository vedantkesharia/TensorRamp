"""Allow simulated scheduling pools to own additional worker inventories."""
from alembic import op
import sqlalchemy as sa

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "scheduling_pool_members",
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_inventories.worker_id"), primary_key=True),
        sa.Column("pool_id", sa.String(36), sa.ForeignKey("scheduling_pools.worker_id", ondelete="CASCADE"), nullable=False),
    )
    op.create_index("ix_scheduling_pool_members_pool_id", "scheduling_pool_members", ["pool_id"])
    op.execute("INSERT INTO scheduling_pool_members (worker_id, pool_id) SELECT worker_id, worker_id FROM scheduling_pools")


def downgrade():
    op.drop_index("ix_scheduling_pool_members_pool_id", table_name="scheduling_pool_members")
    op.drop_table("scheduling_pool_members")
