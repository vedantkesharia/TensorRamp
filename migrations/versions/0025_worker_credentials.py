"""Add isolated worker agent identities and rotating credentials."""
from alembic import op
import sqlalchemy as sa

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "worker_agents",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
        sa.Column("inventory", sa.JSON()),
        sa.Column("inventory_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "worker_credentials",
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_agents.id"), primary_key=True),
        sa.Column("secret_hash", sa.String(64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )


def downgrade():
    op.drop_table("worker_credentials")
    op.drop_table("worker_agents")
