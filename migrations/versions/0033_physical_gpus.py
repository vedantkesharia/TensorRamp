"""Physical GPUs on runtime reservations, what their worker last observed, and evidence that one was given back."""
from alembic import op
import sqlalchemy as sa

revision = "0033"
down_revision = "0032"
branch_labels = None
depends_on = None

BASE = ("(runtime_state NOT IN ('created','running') OR container_id IS NOT NULL) "
        "AND (runtime_state <> 'pending' OR container_id IS NULL) AND (state <> 'released' OR runtime_state = 'terminated')")
OLD_IDENTITY = f"(runtime_state IS NULL AND container_id IS NULL) OR (runtime_state IS NOT NULL AND device_id IS NULL AND {BASE})"
IDENTITY = f"(runtime_state IS NULL AND container_id IS NULL) OR (runtime_state IS NOT NULL AND {BASE})"
GENERATION = ("(runtime_generation IS NULL OR (device_id IS NOT NULL AND runtime_state IS NOT NULL)) AND "
              "(device_id IS NULL OR runtime_state IS NULL OR runtime_state NOT IN ('created','running') OR runtime_generation IS NOT NULL)")
OLD_COST = "(tenant_id IS NOT NULL OR estimated_cost_microusd = 0) AND (runtime_state IS NULL OR estimated_cost_microusd = 0)"
COST = ("(tenant_id IS NOT NULL OR estimated_cost_microusd = 0) AND "
        "(runtime_state IS NULL OR device_id IS NOT NULL OR estimated_cost_microusd = 0)")


RECEIVER = """
    CREATE OR REPLACE FUNCTION tensorramp_dispatch_receiver_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    BEGIN
        IF NEW.state IN ('claimed','acknowledged') THEN
            PERFORM 1
            FROM supervisor_groups origin, supervisor_groups receiver
            WHERE origin.id=NEW.group_id AND receiver.id=NEW.receiver_group_id
              AND origin.scheduler_pool_id=NEW.worker_id AND receiver.scheduler_pool_id=NEW.worker_id
              AND origin.cpu_worker_id=NEW.worker_id AND receiver.cpu_worker_id=NEW.worker_id
              AND {runtime}
              AND origin.image_id=receiver.image_id;
            IF NOT FOUND THEN
                RAISE EXCEPTION 'unauthorized dispatch receiver group' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NULL;
    END;
    $$;
"""
CPU_ONLY = "origin.runtime='resource-cpu' AND receiver.runtime='resource-cpu'"
# A GPU dispatch is received only by the group it was made for.
CPU_OR_OWN_GPU = f"(({CPU_ONLY}) OR (origin.runtime='nvidia-container' AND origin.id=receiver.id))"


def _checks(identity, cost):
    for name, text in (("reservation_runtime_identity", identity), ("reservation_cost_scope", cost)):
        op.drop_constraint(name, "resource_reservations", type_="check")
        op.create_check_constraint(name, "resource_reservations", text)


def upgrade():
    op.execute(RECEIVER.format(runtime=CPU_OR_OWN_GPU))
    # Which boot, container runtime and driver of the worker host the container was created on.
    op.add_column("resource_reservations", sa.Column("runtime_generation", sa.String(64)))
    _checks(IDENTITY, COST)
    op.create_check_constraint("reservation_runtime_generation", "resource_reservations", GENERATION)
    op.create_table(
        "gpu_observations",
        sa.Column("device_id", sa.String(128), sa.ForeignKey("gpu_devices.id"), primary_key=True),
        sa.Column("agent_id", sa.String(36), sa.ForeignKey("worker_identities.agent_id"), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("runtime_generation", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(32)),
        sa.Column("report", sa.JSON(), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("source IN ('nvidia-smi','simulated')", name="gpu_observation_source"),
        sa.CheckConstraint("status IN ('ready','in_use','blocked','missing')", name="gpu_observation_status"),
        sa.CheckConstraint("(status IN ('ready','in_use')) = (reason IS NULL)", name="gpu_observation_reason"),
    )
    op.create_table(
        "gpu_releases",
        sa.Column("reservation_id", sa.String(36), sa.ForeignKey("resource_reservations.id"), primary_key=True),
        sa.Column("device_id", sa.String(128), sa.ForeignKey("gpu_devices.id"), nullable=False),
        sa.Column("agent_id", sa.String(36), sa.ForeignKey("worker_identities.agent_id"), nullable=False),
        sa.Column("attempt_id", sa.String(36), sa.ForeignKey("execution_attempts.id"), nullable=False),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False),
        sa.Column("container_id", sa.String(64)),
        sa.Column("runtime_generation", sa.String(64), nullable=False),
        sa.Column("workload_ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("device_confirmed_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("device_confirmed_at IS NULL OR device_confirmed_at >= workload_ended_at", name="gpu_release_order"),
    )
    op.execute("""
        CREATE FUNCTION tensorramp_gpu_reservation_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF NEW.device_id IS DISTINCT FROM OLD.device_id THEN
                RAISE EXCEPTION 'a reservation cannot change its GPU' USING ERRCODE='23514';
            END IF;
            -- Before an attempt exists no container can exist. After that, only evidence for exactly this attempt counts.
            IF NEW.runtime_state = 'terminated' AND OLD.runtime_state <> 'terminated' AND NEW.attempt_id IS NOT NULL
               AND NOT EXISTS (
                SELECT 1 FROM gpu_releases g JOIN local_cpu_pools p ON p.agent_id = g.agent_id AND p.worker_id = NEW.worker_id
                WHERE g.reservation_id = NEW.id AND g.device_id = NEW.device_id AND g.attempt_id = NEW.attempt_id
                  AND g.fencing_token = NEW.fencing_token AND g.container_id IS NOT DISTINCT FROM NEW.container_id
                  AND g.device_confirmed_at IS NOT NULL) THEN
                RAISE EXCEPTION 'GPU release is not proven' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER gpu_reservation_guard BEFORE UPDATE ON resource_reservations FOR EACH ROW
        WHEN (OLD.device_id IS NOT NULL AND OLD.runtime_state IS NOT NULL)
        EXECUTE FUNCTION tensorramp_gpu_reservation_guard();
        CREATE FUNCTION tensorramp_gpu_release_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR OLD.device_confirmed_at IS NOT NULL
               OR (to_jsonb(NEW) - 'device_confirmed_at' - 'runtime_generation')
                  IS DISTINCT FROM (to_jsonb(OLD) - 'device_confirmed_at' - 'runtime_generation') THEN
                RAISE EXCEPTION 'GPU release evidence cannot be changed' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER gpu_release_guard BEFORE UPDATE OR DELETE ON gpu_releases
        FOR EACH ROW EXECUTE FUNCTION tensorramp_gpu_release_guard();
    """)


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM gpu_observations) OR EXISTS (SELECT 1 FROM gpu_releases)
               OR EXISTS (SELECT 1 FROM resource_reservations WHERE device_id IS NOT NULL AND runtime_state IS NOT NULL) THEN
                RAISE EXCEPTION 'refusing to drop physical GPU records';
            END IF;
        END $$;
        DROP TRIGGER gpu_reservation_guard ON resource_reservations;
        DROP FUNCTION tensorramp_gpu_reservation_guard();
    """)
    op.execute(RECEIVER.format(runtime=CPU_ONLY))
    op.drop_table("gpu_releases")
    op.execute("DROP FUNCTION tensorramp_gpu_release_guard()")
    op.drop_table("gpu_observations")
    op.drop_constraint("reservation_runtime_generation", "resource_reservations", type_="check")
    _checks(OLD_IDENTITY, OLD_COST)
    op.drop_column("resource_reservations", "runtime_generation")
