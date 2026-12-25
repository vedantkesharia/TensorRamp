"""Require managed results for jobs started by local worker brokers."""
from alembic import op
import sqlalchemy as sa

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("training_jobs", sa.Column("managed_result_required", sa.Boolean(),
                                             server_default=sa.false(), nullable=False))
    op.execute("""
        CREATE FUNCTION tensorramp_keep_managed_result_policy() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF OLD.managed_result_required AND NOT NEW.managed_result_required THEN
                RAISE EXCEPTION 'managed result policy cannot be removed' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER managed_result_policy_immutable
        BEFORE UPDATE ON training_jobs
        FOR EACH ROW EXECUTE FUNCTION tensorramp_keep_managed_result_policy();
    """)
    op.execute("""
        CREATE FUNCTION tensorramp_check_managed_job_completion() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.state = 'succeeded' AND NEW.managed_result_required THEN
                PERFORM 1 FROM managed_results AS r
                JOIN execution_attempts AS a ON a.id = r.attempt_id AND a.job_id = NEW.id
                WHERE r.job_id = NEW.id AND r.fencing_token = NEW.lease_token
                  AND a.state = 'succeeded' AND a.fencing_token = r.fencing_token
                  AND a.worker_id = r.worker_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'managed job completion requires a managed result'
                        USING ERRCODE = '23514';
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER managed_job_completion_guard
        AFTER INSERT OR UPDATE ON training_jobs DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION tensorramp_check_managed_job_completion();
    """)


def downgrade():
    op.execute("DROP TRIGGER managed_job_completion_guard ON training_jobs")
    op.execute("DROP FUNCTION tensorramp_check_managed_job_completion()")
    op.execute("DROP TRIGGER managed_result_policy_immutable ON training_jobs")
    op.execute("DROP FUNCTION tensorramp_keep_managed_result_policy()")
    op.drop_column("training_jobs", "managed_result_required")
