"""Recheck checkpoint authority at commit and prohibit metadata updates."""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION tensorramp_check_checkpoint_commit() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            PERFORM 1
            FROM training_jobs AS j
            JOIN managed_checkpoints AS c ON c.id = NEW.checkpoint_id AND c.job_id = j.id
            JOIN execution_attempts AS a ON a.id = c.attempt_id AND a.job_id = j.id
            WHERE j.id = NEW.job_id AND j.state = 'running'
              AND j.lease_worker_id = c.worker_id AND j.lease_token = c.fencing_token
              AND j.lease_expires_at > clock_timestamp()
              AND a.worker_id = c.worker_id AND a.fencing_token = c.fencing_token
              AND a.state = 'running'
            FOR UPDATE OF j, a;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'checkpoint lease is not current at commit'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END;
        $$;
    """)
    op.execute("""
        CREATE CONSTRAINT TRIGGER checkpoint_commit_lease_guard
        AFTER INSERT OR UPDATE ON latest_checkpoints
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION tensorramp_check_checkpoint_commit();
    """)
    op.execute("""
        CREATE FUNCTION tensorramp_immutable_checkpoint() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'checkpoint metadata is immutable'
                USING ERRCODE = '23514';
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER checkpoint_metadata_immutable
        BEFORE UPDATE ON managed_checkpoints
        FOR EACH ROW EXECUTE FUNCTION tensorramp_immutable_checkpoint();
    """)


def downgrade():
    op.execute("DROP TRIGGER checkpoint_metadata_immutable ON managed_checkpoints")
    op.execute("DROP FUNCTION tensorramp_immutable_checkpoint()")
    op.execute("DROP TRIGGER checkpoint_commit_lease_guard ON latest_checkpoints")
    op.execute("DROP FUNCTION tensorramp_check_checkpoint_commit()")
