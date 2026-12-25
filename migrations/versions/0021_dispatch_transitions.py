"""Guard immutable dispatch identity and ownership epochs."""
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE FUNCTION tensorramp_dispatch_transition() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.id,NEW.job_id,NEW.group_id,NEW.reservation_id,NEW.worker_id,NEW.launch_id,NEW.created_at)
               IS DISTINCT FROM (OLD.id,OLD.job_id,OLD.group_id,OLD.reservation_id,OLD.worker_id,OLD.launch_id,OLD.created_at)
               OR NOT (
                   (OLD.state='pending' AND NEW.state='claimed' AND NEW.epoch=OLD.epoch+1)
                   OR (OLD.state='claimed' AND NEW.state='claimed' AND OLD.owner_expires_at<=clock_timestamp() AND NEW.epoch=OLD.epoch+1)
                   OR (OLD.state='claimed' AND NEW.state='acknowledged' AND NEW.epoch=OLD.epoch AND NEW.owner_id=OLD.owner_id AND NEW.owner_expires_at=OLD.owner_expires_at)
                   OR (OLD.state IN ('pending','claimed') AND NEW.state='abandoned' AND NEW.epoch=OLD.epoch)
               ) THEN
                RAISE EXCEPTION 'invalid dispatch transition' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER dispatch_transition_guard BEFORE UPDATE ON dispatches
        FOR EACH ROW EXECUTE FUNCTION tensorramp_dispatch_transition();
    """)


def downgrade():
    op.execute("DROP TRIGGER dispatch_transition_guard ON dispatches")
    op.execute("DROP FUNCTION tensorramp_dispatch_transition()")
