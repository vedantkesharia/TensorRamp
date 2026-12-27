"""Add immutable inference benchmark evidence and its tracking event kind."""
from alembic import op
import sqlalchemy as sa

revision = "0031"
down_revision = "0030"
branch_labels = None
depends_on = None

HASHES = ("run_sha256", "archive_sha256", "evidence_sha256", "source_package_sha256", "adapter_package_sha256",
          "plan_sha256", "adapter_config_sha256", "adapter_model_sha256")


def upgrade():
    op.create_table(
        "inference_benchmarks",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("experiment_version", sa.String(16), nullable=False),
        sa.Column("evidence_class", sa.String(16), nullable=False),
        sa.Column("completeness", sa.String(16), nullable=False),
        *(sa.Column(name, sa.String(64), nullable=False) for name in HASHES),
        sa.Column("archive_name", sa.String(200), nullable=False),
        sa.Column("archive_bytes", sa.BigInteger(), nullable=False),
        sa.Column("archive_uri", sa.String(), nullable=False),
        sa.Column("archive_created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("session_started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("model_reference", sa.String(500), nullable=False),
        sa.Column("model_revision", sa.String(200), nullable=False),
        sa.Column("adapter_name", sa.String(200), nullable=False),
        sa.Column("training_result_id", sa.String(36), sa.ForeignKey("experiment_results.id"), nullable=False),
        sa.Column("training_artifact_id", sa.String(36), sa.ForeignKey("artifacts.id"), nullable=False),
        *(sa.Column(name, sa.JSON(), nullable=False)
          for name in ("hardware", "runtime", "serving", "workload", "slo", "problems", "warnings")),
        sa.Column("cell_count", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("archive_sha256", name="inference_benchmark_archive_unique"),
        sa.UniqueConstraint("run_sha256", "completeness", name="inference_benchmark_run_unique"),
        sa.CheckConstraint("evidence_class = 'manual_gpu'", name="inference_benchmark_evidence_class"),
        sa.CheckConstraint("completeness IN ('complete','partial')", name="inference_benchmark_completeness"),
        sa.CheckConstraint("completeness = 'partial' OR cell_count = 21", name="inference_benchmark_complete_cells"),
        sa.CheckConstraint("cell_count > 0 AND archive_bytes > 0", name="inference_benchmark_positive"),
        sa.CheckConstraint(" AND ".join(f"length({name}) = 64" for name in HASHES),
                           name="inference_benchmark_hash_length"),
    )
    op.create_index("ix_inference_benchmarks_history", "inference_benchmarks", ["created_at", "id"])
    op.create_index("ix_inference_benchmarks_class", "inference_benchmarks",
                    ["evidence_class", "completeness", "created_at"])
    op.create_table(
        "inference_benchmark_cells",
        sa.Column("benchmark_id", sa.String(36), sa.ForeignKey("inference_benchmarks.id"), primary_key=True),
        sa.Column("name", sa.String(32), primary_key=True),
        sa.Column("server", sa.String(8), nullable=False),
        sa.Column("target", sa.String(8), nullable=False),
        sa.Column("concurrency", sa.Integer(), nullable=False),
        sa.Column("repeat", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("problems", sa.JSON(), nullable=False),
        sa.Column("workload_id", sa.String(64), nullable=False),
        sa.Column("workload_sha256", sa.String(64), nullable=False),
        sa.Column("report_path", sa.String(200), nullable=False),
        sa.Column("report_sha256", sa.String(64), nullable=False),
        sa.Column("offered", sa.Integer(), nullable=False),
        sa.Column("succeeded", sa.Integer(), nullable=False),
        sa.Column("failures", sa.JSON(), nullable=False),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("unavailable", sa.JSON(), nullable=False),
        sa.UniqueConstraint("benchmark_id", "server", "target", "concurrency", "repeat",
                            name="inference_cell_identity"),
        sa.CheckConstraint("server IN ('lora','base') AND target IN ('base','adapter') "
                           "AND (server = 'lora' OR target = 'base')", name="inference_cell_target"),
        sa.CheckConstraint("state IN ('complete','cut_off')", name="inference_cell_state"),
        sa.CheckConstraint("concurrency > 0 AND repeat > 0 AND succeeded >= 0 AND succeeded <= offered",
                           name="inference_cell_counts"),
        sa.CheckConstraint("length(workload_sha256) = 64 AND length(report_sha256) = 64",
                           name="inference_cell_hash_length"),
    )
    op.create_index("ix_inference_cells_level", "inference_benchmark_cells", ["target", "concurrency", "benchmark_id"])
    op.execute("""
        CREATE FUNCTION tensorramp_immutable_inference_evidence() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'registered inference evidence is immutable' USING ERRCODE = '23514';
        END;
        $$;
    """)
    # Checked at commit: a benchmark always has exactly its declared cells, so none can be missing or added later.
    op.execute("""
        CREATE FUNCTION tensorramp_sealed_inference_benchmark() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            identity text := to_jsonb(NEW) ->> TG_ARGV[0];
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM inference_benchmarks b WHERE b.id = identity
                AND b.cell_count = (SELECT count(*) FROM inference_benchmark_cells c WHERE c.benchmark_id = b.id)
                AND (b.completeness = 'partial' OR NOT EXISTS (
                    SELECT 1 FROM inference_benchmark_cells c WHERE c.benchmark_id = b.id AND c.state <> 'complete'))
            ) THEN
                RAISE EXCEPTION 'inference benchmark cells do not match the registered benchmark'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    for table, key in (("inference_benchmarks", "id"), ("inference_benchmark_cells", "benchmark_id")):
        op.execute(f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
                   "FOR EACH ROW EXECUTE FUNCTION tensorramp_immutable_inference_evidence()")
        op.execute(f"CREATE TRIGGER {table}_no_truncate BEFORE TRUNCATE ON {table} "
                   "FOR EACH STATEMENT EXECUTE FUNCTION tensorramp_immutable_inference_evidence()")
        op.execute(f"CREATE CONSTRAINT TRIGGER {table}_sealed AFTER INSERT ON {table} DEFERRABLE INITIALLY DEFERRED "
                   f"FOR EACH ROW EXECUTE FUNCTION tensorramp_sealed_inference_benchmark('{key}')")
    # Inference evidence has no training job; every other event still needs one.
    op.drop_constraint("tracking_outbox_result_kind", "tracking_outbox", type_="check")
    op.create_check_constraint("tracking_outbox_result_kind", "tracking_outbox",
                               "result_kind IN ('manual','managed','inference')")
    op.alter_column("tracking_outbox", "job_id", existing_type=sa.String(36), nullable=True)
    op.create_check_constraint("tracking_outbox_job_required", "tracking_outbox",
                               "(result_kind = 'inference') = (job_id IS NULL)")


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM inference_benchmarks)
               OR EXISTS (SELECT 1 FROM tracking_outbox WHERE result_kind = 'inference') THEN
                RAISE EXCEPTION 'refusing to drop registered inference evidence';
            END IF;
        END $$;
    """)
    op.drop_constraint("tracking_outbox_job_required", "tracking_outbox", type_="check")
    op.alter_column("tracking_outbox", "job_id", existing_type=sa.String(36), nullable=False)
    op.drop_constraint("tracking_outbox_result_kind", "tracking_outbox", type_="check")
    op.create_check_constraint("tracking_outbox_result_kind", "tracking_outbox", "result_kind IN ('manual','managed')")
    op.drop_table("inference_benchmark_cells")
    op.drop_table("inference_benchmarks")
    op.execute("DROP FUNCTION tensorramp_sealed_inference_benchmark()")
    op.execute("DROP FUNCTION tensorramp_immutable_inference_evidence()")
