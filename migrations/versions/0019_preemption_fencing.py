"""Commit-time preemption fencing and immutable request identity."""
from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("preemption_requests", sa.Column("termination_lease_expires_at", sa.DateTime(timezone=True)))
    op.execute("""
        CREATE FUNCTION tensorramp_preemption_transition() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.id, NEW.victim_job_id, NEW.requester_job_id, NEW.attempt_id, NEW.reservation_id,
                NEW.worker_id, NEW.launch_id, NEW.fencing_token, NEW.policy_version, NEW.requested_at, NEW.deadline_at)
                IS DISTINCT FROM (OLD.id, OLD.victim_job_id, OLD.requester_job_id, OLD.attempt_id, OLD.reservation_id,
                OLD.worker_id, OLD.launch_id, OLD.fencing_token, OLD.policy_version, OLD.requested_at, OLD.deadline_at)
                OR NEW.decision::jsonb IS DISTINCT FROM OLD.decision::jsonb
                OR (OLD.checkpoint_id IS NOT NULL AND (NEW.checkpoint_id, NEW.checkpoint_accepted_at)
                    IS DISTINCT FROM (OLD.checkpoint_id, OLD.checkpoint_accepted_at))
                OR (OLD.termination_confirmed_at IS NOT NULL AND (NEW.termination_confirmed_at, NEW.termination_lease_expires_at)
                    IS DISTINCT FROM (OLD.termination_confirmed_at, OLD.termination_lease_expires_at))
                OR NOT ((OLD.state = 'requested' AND NEW.state IN ('stopping','cancelled','failed'))
                     OR (OLD.state = 'stopping' AND NEW.state IN ('termination_confirmed','cancelled','failed'))
                     OR (OLD.state = 'termination_confirmed' AND NEW.state = 'completed')) THEN
                RAISE EXCEPTION 'invalid preemption transition' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER preemption_transition_guard BEFORE UPDATE ON preemption_requests
        FOR EACH ROW EXECUTE FUNCTION tensorramp_preemption_transition();
    """)
    op.execute("""
        CREATE FUNCTION tensorramp_preemption_commit() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE request preemption_requests%ROWTYPE;
        BEGIN
            SELECT * INTO request FROM preemption_requests WHERE id=NEW.id;
            IF request.state IN ('requested','stopping') THEN
                PERFORM 1 FROM training_jobs j, execution_attempts a, resource_reservations r
                WHERE j.id=request.victim_job_id AND a.id=request.attempt_id AND r.id=request.reservation_id
                  AND a.job_id=j.id AND r.job_id=j.id AND r.attempt_id=a.id
                  AND j.state='running' AND a.state='running' AND r.state='claimed' AND r.runtime_state='running'
                  AND j.lease_worker_id=request.worker_id AND a.worker_id=request.worker_id AND r.worker_id=request.worker_id
                  AND j.lease_token=request.fencing_token AND a.fencing_token=request.fencing_token AND r.fencing_token=request.fencing_token
                  AND r.launch_id=request.launch_id AND j.lease_expires_at>clock_timestamp() AND request.deadline_at>clock_timestamp();
                IF NOT FOUND THEN RAISE EXCEPTION 'preemption lease is not current at commit' USING ERRCODE='23514'; END IF;
                IF request.state='stopping' THEN
                    PERFORM 1 FROM managed_checkpoints c JOIN latest_checkpoints l ON l.checkpoint_id=c.id AND l.job_id=c.job_id
                    WHERE c.id=request.checkpoint_id AND c.attempt_id=request.attempt_id AND c.fencing_token=request.fencing_token;
                    IF NOT FOUND THEN RAISE EXCEPTION 'preemption checkpoint is not authoritative' USING ERRCODE='23514'; END IF;
                END IF;
            ELSIF request.state='termination_confirmed' THEN
                PERFORM 1 FROM training_jobs j, execution_attempts a, resource_reservations r
                WHERE j.id=request.victim_job_id AND a.id=request.attempt_id AND r.id=request.reservation_id
                  AND j.state='queued' AND j.lease_token=request.fencing_token AND j.lease_worker_id IS NULL
                  AND a.state='preempted' AND a.job_id=j.id AND a.fencing_token=request.fencing_token
                  AND r.job_id=j.id AND r.attempt_id=a.id AND r.state='claimed' AND r.release_reason='preempted'
                  AND request.termination_lease_expires_at>clock_timestamp() AND request.deadline_at>clock_timestamp();
                IF NOT FOUND THEN RAISE EXCEPTION 'preemption termination authority expired at commit' USING ERRCODE='23514'; END IF;
            ELSIF request.state='completed' THEN
                PERFORM 1 FROM resource_reservations r JOIN execution_attempts a ON a.id=r.attempt_id
                WHERE r.id=request.reservation_id AND r.state='released' AND r.runtime_state='terminated'
                  AND r.release_reason='preempted' AND a.id=request.attempt_id AND a.state='preempted';
                IF NOT FOUND THEN RAISE EXCEPTION 'preemption completion requires physical release' USING ERRCODE='23514'; END IF;
            END IF;
            RETURN NULL;
        END;
        $$;
        CREATE CONSTRAINT TRIGGER preemption_commit_guard AFTER INSERT OR UPDATE ON preemption_requests
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION tensorramp_preemption_commit();
    """)


def downgrade():
    op.execute("DROP TRIGGER preemption_commit_guard ON preemption_requests; DROP FUNCTION tensorramp_preemption_commit()")
    op.execute("DROP TRIGGER preemption_transition_guard ON preemption_requests; DROP FUNCTION tensorramp_preemption_transition()")
    op.drop_column("preemption_requests", "termination_lease_expires_at")
