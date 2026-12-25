"""Persist validated manual CUDA comparisons separately from pilot results."""
from alembic import op
import sqlalchemy as sa

revision = "0028"
down_revision = "0027"
branch_labels = None
depends_on = None


def upgrade():
    op.create_unique_constraint(
        "experiment_result_id_job_unique", "experiment_results", ["id", "job_id"]
    )
    op.create_table(
        "experiment_comparisons",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "job_id",
            sa.String(36),
            sa.ForeignKey("training_jobs.id"),
            nullable=False,
        ),
        sa.Column("smoke_result_id", sa.String(36), nullable=False),
        sa.Column("control_result_id", sa.String(36), nullable=False),
        sa.Column("interrupted_result_id", sa.String(36), nullable=False),
        sa.Column("resumed_result_id", sa.String(36), nullable=False),
        sa.Column("report_sha256", sa.String(64), nullable=False),
        sa.Column("bundle_sha256", sa.String(64), nullable=False),
        sa.Column("bundle_uri", sa.String(), nullable=False),
        sa.Column("comparison_metadata", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("job_id", name="experiment_comparison_job_unique"),
        sa.ForeignKeyConstraint(
            ["smoke_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_smoke_result_job_fk",
        ),
        sa.ForeignKeyConstraint(
            ["control_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_control_result_job_fk",
        ),
        sa.ForeignKeyConstraint(
            ["interrupted_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_interrupted_result_job_fk",
        ),
        sa.ForeignKeyConstraint(
            ["resumed_result_id", "job_id"],
            ["experiment_results.id", "experiment_results.job_id"],
            name="comparison_resumed_result_job_fk",
        ),
        sa.CheckConstraint(
            "smoke_result_id <> control_result_id AND "
            "smoke_result_id <> interrupted_result_id AND "
            "smoke_result_id <> resumed_result_id AND "
            "control_result_id <> interrupted_result_id AND "
            "control_result_id <> resumed_result_id AND "
            "interrupted_result_id <> resumed_result_id",
            name="experiment_comparison_distinct_results",
        ),
        sa.CheckConstraint(
            "length(report_sha256) = 64 AND length(bundle_sha256) = 64",
            name="experiment_comparison_hash_length",
        ),
    )
    op.execute("""
        CREATE FUNCTION tensorramp_immutable_experiment_comparison() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'experiment comparison metadata is immutable'
                USING ERRCODE = '23514';
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER experiment_comparison_immutable
        BEFORE UPDATE OR DELETE ON experiment_comparisons
        FOR EACH ROW EXECUTE FUNCTION tensorramp_immutable_experiment_comparison();
    """)


def downgrade():
    op.execute("DROP TRIGGER experiment_comparison_immutable ON experiment_comparisons")
    op.execute("DROP FUNCTION tensorramp_immutable_experiment_comparison()")
    op.drop_table("experiment_comparisons")
    op.drop_constraint(
        "experiment_result_id_job_unique", "experiment_results", type_="unique"
    )
