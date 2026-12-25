"""Persist retry limits and execution failure outcomes."""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("training_jobs", sa.Column("max_attempts", sa.Integer(), server_default="3", nullable=False))
    op.create_check_constraint("job_max_attempts_positive", "training_jobs", "max_attempts >= 1")
    op.add_column("execution_attempts", sa.Column("ended_at", sa.DateTime(timezone=True)))
    op.add_column("execution_attempts", sa.Column("failure_reason", sa.String(64)))


def downgrade():
    op.drop_column("execution_attempts", "failure_reason")
    op.drop_column("execution_attempts", "ended_at")
    op.drop_constraint("job_max_attempts_positive", "training_jobs", type_="check")
    op.drop_column("training_jobs", "max_attempts")
