"""Fenced, immutable execution-managed final results."""
from alembic import op
import sqlalchemy as sa

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "managed_results",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False, unique=True),
        sa.Column("attempt_id", sa.String(36), sa.ForeignKey("execution_attempts.id"), nullable=False),
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("workers.id"), nullable=False),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False),
        sa.Column("checkpoint_id", sa.String(36), nullable=False),
        sa.Column("result_sha256", sa.String(64), nullable=False),
        sa.Column("result_metadata", sa.JSON(), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["checkpoint_id", "job_id"], ["managed_checkpoints.id", "managed_checkpoints.job_id"],
                                name="managed_result_checkpoint_job_fk"),
        sa.CheckConstraint("fencing_token > 0", name="managed_result_token_positive"),
    )
    op.execute("""
        CREATE FUNCTION tensorramp_prepare_managed_result() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE expiry timestamptz;
        BEGIN
            SELECT j.lease_expires_at INTO expiry
            FROM training_jobs AS j
            JOIN execution_attempts AS a ON a.id = NEW.attempt_id AND a.job_id = j.id
            JOIN latest_checkpoints AS l ON l.job_id = j.id AND l.checkpoint_id = NEW.checkpoint_id
            WHERE j.id = NEW.job_id AND j.state = 'running'
              AND j.lease_worker_id = NEW.worker_id AND j.lease_token = NEW.fencing_token
              AND j.lease_expires_at > clock_timestamp()
              AND a.state = 'running' AND a.worker_id = NEW.worker_id
              AND a.fencing_token = NEW.fencing_token
            FOR UPDATE OF j, a;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'current execution lease required for managed result'
                    USING ERRCODE = '23514';
            END IF;
            NEW.lease_expires_at := expiry;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER managed_result_prepare
        BEFORE INSERT ON managed_results
        FOR EACH ROW EXECUTE FUNCTION tensorramp_prepare_managed_result();
    """)
    op.execute("""
        CREATE FUNCTION tensorramp_check_managed_result_commit() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM 1
            FROM training_jobs AS j
            JOIN execution_attempts AS a ON a.id = NEW.attempt_id AND a.job_id = j.id
            JOIN latest_checkpoints AS l ON l.job_id = j.id AND l.checkpoint_id = NEW.checkpoint_id
            WHERE j.id = NEW.job_id AND j.state = 'succeeded' AND j.lease_token = NEW.fencing_token
              AND j.lease_worker_id IS NULL AND j.lease_expires_at IS NULL
              AND a.state = 'succeeded' AND a.worker_id = NEW.worker_id
              AND a.fencing_token = NEW.fencing_token AND NEW.lease_expires_at > clock_timestamp()
            FOR UPDATE OF j, a;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'managed result lease is not current at commit'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER managed_result_commit_guard
        AFTER INSERT ON managed_results DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION tensorramp_check_managed_result_commit();
    """)
    op.execute("""
        CREATE FUNCTION tensorramp_immutable_managed_result() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'managed result metadata is immutable' USING ERRCODE = '23514';
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER managed_result_immutable
        BEFORE UPDATE OR DELETE ON managed_results
        FOR EACH ROW EXECUTE FUNCTION tensorramp_immutable_managed_result();
    """)


def downgrade():
    op.execute("DROP TRIGGER managed_result_immutable ON managed_results")
    op.execute("DROP FUNCTION tensorramp_immutable_managed_result()")
    op.execute("DROP TRIGGER managed_result_commit_guard ON managed_results")
    op.execute("DROP FUNCTION tensorramp_check_managed_result_commit()")
    op.execute("DROP TRIGGER managed_result_prepare ON managed_results")
    op.execute("DROP FUNCTION tensorramp_prepare_managed_result()")
    op.drop_table("managed_results")
