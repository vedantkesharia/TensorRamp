"""Authorize durable CPU dispatch delivery to equivalent pool groups."""
from alembic import op
import sqlalchemy as sa

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "dispatches",
        sa.Column("receiver_group_id", sa.String(36), sa.ForeignKey("supervisor_groups.id")),
    )
    op.execute(
        "ALTER TABLE dispatches ADD CONSTRAINT dispatch_receiver_state "
        "CHECK (state NOT IN ('claimed','acknowledged') OR receiver_group_id IS NOT NULL) NOT VALID"
    )
    op.create_index(
        "ix_dispatch_delivery_state_time",
        "dispatches",
        ["state", "owner_expires_at", "created_at", "id"],
    )
    op.execute("""
        CREATE OR REPLACE FUNCTION tensorramp_dispatch_transition() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF (NEW.id,NEW.job_id,NEW.group_id,NEW.reservation_id,NEW.worker_id,NEW.launch_id,NEW.created_at)
               IS DISTINCT FROM (OLD.id,OLD.job_id,OLD.group_id,OLD.reservation_id,OLD.worker_id,OLD.launch_id,OLD.created_at)
               OR NOT (
                   (OLD.state='pending' AND NEW.state='claimed' AND NEW.epoch=OLD.epoch+1 AND NEW.receiver_group_id IS NOT NULL)
                   OR (OLD.state='claimed' AND NEW.state='claimed' AND OLD.owner_expires_at<=clock_timestamp()
                       AND NEW.epoch=OLD.epoch+1 AND NEW.receiver_group_id IS NOT NULL)
                   OR (OLD.state='claimed' AND NEW.state='acknowledged' AND NEW.epoch=OLD.epoch
                       AND NEW.owner_id=OLD.owner_id AND NEW.owner_expires_at=OLD.owner_expires_at
                       AND NEW.receiver_group_id=OLD.receiver_group_id)
                   OR (OLD.state IN ('pending','claimed') AND NEW.state='abandoned'
                       AND NEW.epoch=OLD.epoch AND NEW.receiver_group_id IS NOT DISTINCT FROM OLD.receiver_group_id)
               ) THEN
                RAISE EXCEPTION 'invalid dispatch transition' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;

        CREATE FUNCTION tensorramp_dispatch_receiver_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.state IN ('claimed','acknowledged') THEN
                PERFORM 1
                FROM supervisor_groups origin, supervisor_groups receiver
                WHERE origin.id=NEW.group_id AND receiver.id=NEW.receiver_group_id
                  AND origin.scheduler_pool_id=NEW.worker_id AND receiver.scheduler_pool_id=NEW.worker_id
                  AND origin.cpu_worker_id=NEW.worker_id AND receiver.cpu_worker_id=NEW.worker_id
                  AND origin.runtime='resource-cpu' AND receiver.runtime='resource-cpu'
                  AND origin.image_id=receiver.image_id;
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'unauthorized dispatch receiver group' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$;
        CREATE CONSTRAINT TRIGGER dispatch_receiver_guard
        AFTER INSERT OR UPDATE ON dispatches DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION tensorramp_dispatch_receiver_guard();
    """)


def downgrade():
    op.execute("DROP TRIGGER dispatch_receiver_guard ON dispatches")
    op.execute("DROP FUNCTION tensorramp_dispatch_receiver_guard()")
    op.execute("""
        CREATE OR REPLACE FUNCTION tensorramp_dispatch_transition() RETURNS trigger LANGUAGE plpgsql AS $$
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
    """)
    op.drop_index("ix_dispatch_delivery_state_time", table_name="dispatches")
    op.drop_constraint("dispatch_receiver_state", "dispatches", type_="check")
    op.drop_column("dispatches", "receiver_group_id")
