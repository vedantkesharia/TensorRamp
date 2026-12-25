"""Persist supervisor group capacity and execution boundary."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "supervisor_groups",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("store", sa.String(), nullable=False),
        sa.Column("staging", sa.String(), nullable=False),
        sa.Column("logs", sa.String(), nullable=False),
        sa.Column("runtime", sa.String(32), nullable=False),
        sa.Column("image_id", sa.String(71)),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.CheckConstraint("concurrency >= 1 AND concurrency <= 16", name="supervisor_group_concurrency"),
    )


def downgrade():
    op.drop_table("supervisor_groups")
