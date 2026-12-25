"""Index stable group-scoped keyset candidate scans."""
from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade():
    op.drop_index("ix_supervised_jobs_group_id", table_name="supervised_jobs")
    op.create_index(
        "ix_supervised_group_job",
        "supervised_jobs",
        ["group_id", "job_id"],
    )


def downgrade():
    op.drop_index("ix_supervised_group_job", table_name="supervised_jobs")
    op.create_index("ix_supervised_jobs_group_id", "supervised_jobs", ["group_id"])
