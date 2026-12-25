"""Recheck agent credential authority when an execution lease commits."""
from alembic import op

revision = "0027"
down_revision = "0026"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION tensorramp_agent_lease_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.lease_expires_at IS DISTINCT FROM OLD.lease_expires_at THEN
                IF EXISTS (
                    SELECT 1 FROM training_jobs j
                    JOIN dispatches d ON d.job_id=j.id AND d.worker_id=j.lease_worker_id
                        AND d.fencing_token=j.lease_token AND d.state='acknowledged'
                    WHERE j.id=NEW.id AND j.state='running' AND d.agent_id IS NOT NULL
                      AND NOT EXISTS (
                          SELECT 1 FROM worker_agent_bindings b
                          JOIN worker_credentials c ON c.worker_id=b.agent_id
                          WHERE b.agent_id=d.agent_id AND b.worker_id=d.worker_id
                            AND c.revoked_at IS NULL AND c.expires_at>clock_timestamp()
                      )
                ) THEN
                    RAISE EXCEPTION 'worker lease authority expired' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$;
        CREATE CONSTRAINT TRIGGER agent_lease_commit_guard
        AFTER UPDATE ON training_jobs DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION tensorramp_agent_lease_guard();
    """)


def downgrade():
    op.execute("DROP TRIGGER agent_lease_commit_guard ON training_jobs")
    op.execute("DROP FUNCTION tensorramp_agent_lease_guard()")
