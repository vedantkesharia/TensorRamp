"""Durable ownership for resource-backed launch dispatch."""
from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "dispatches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False),
        sa.Column("group_id", sa.String(36), sa.ForeignKey("supervisor_groups.id"), nullable=False),
        sa.Column("reservation_id", sa.String(36), sa.ForeignKey("resource_reservations.id"), nullable=False, unique=True),
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("workers.id"), nullable=False),
        sa.Column("launch_id", sa.String(36), nullable=False, unique=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("epoch", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("owner_id", sa.String(36)),
        sa.Column("owner_expires_at", sa.DateTime(timezone=True)),
        sa.Column("attempt_id", sa.String(36), sa.ForeignKey("execution_attempts.id")),
        sa.Column("fencing_token", sa.BigInteger()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("state IN ('pending','claimed','acknowledged','abandoned')", name="dispatch_state"),
        sa.CheckConstraint("epoch >= 0 AND ((state = 'pending' AND owner_id IS NULL AND owner_expires_at IS NULL) OR (state = 'claimed' AND owner_id IS NOT NULL AND owner_expires_at IS NOT NULL) OR state IN ('acknowledged','abandoned'))", name="dispatch_owner_state"),
    )
    op.create_index("ix_dispatches_group_id", "dispatches", ["group_id"])
    op.execute("""
        CREATE FUNCTION tensorramp_dispatch_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE d dispatches%ROWTYPE;
        BEGIN
            SELECT * INTO d FROM dispatches WHERE id = NEW.id;
            IF d.state IN ('pending', 'claimed') THEN
                PERFORM 1 FROM training_jobs j, supervised_jobs s, resource_reservations r
                WHERE j.id = d.job_id AND s.job_id = j.id AND r.id = d.reservation_id
                  AND s.group_id = d.group_id AND s.launch_id = d.launch_id
                  AND s.launch_worker_id = d.worker_id AND s.launch_expires_at > clock_timestamp()
                  AND j.state = 'queued' AND r.job_id = j.id AND r.launch_id = d.launch_id
                  AND r.worker_id = d.worker_id AND r.state = 'reserved' AND r.runtime_state = 'pending';
                IF NOT FOUND THEN RAISE EXCEPTION 'invalid dispatch reservation' USING ERRCODE='23514'; END IF;
                IF d.state = 'claimed' AND d.owner_expires_at <= clock_timestamp() THEN
                    RAISE EXCEPTION 'dispatch ownership expired at commit' USING ERRCODE='23514';
                END IF;
            ELSIF d.state = 'acknowledged' THEN
                PERFORM 1 FROM training_jobs j, execution_attempts a, resource_reservations r
                WHERE j.id=d.job_id AND a.id=d.attempt_id AND r.id=d.reservation_id
                  AND j.state='running' AND j.lease_worker_id=d.worker_id AND j.lease_token=d.fencing_token
                  AND j.lease_expires_at>clock_timestamp() AND d.owner_expires_at>clock_timestamp()
                  AND a.job_id=j.id AND a.worker_id=d.worker_id AND a.fencing_token=d.fencing_token AND a.state='running'
                  AND r.job_id=j.id AND r.launch_id=d.launch_id AND r.attempt_id=a.id AND r.state='claimed';
                IF NOT FOUND THEN RAISE EXCEPTION 'dispatch acknowledgement lost authority' USING ERRCODE='23514'; END IF;
            END IF;
            RETURN NULL;
        END;
        $$;
        CREATE CONSTRAINT TRIGGER dispatch_commit_guard AFTER INSERT OR UPDATE ON dispatches
        DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION tensorramp_dispatch_guard();
    """)


def downgrade():
    op.drop_table("dispatches")
    op.execute("DROP FUNCTION tensorramp_dispatch_guard()")
