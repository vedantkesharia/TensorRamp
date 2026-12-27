"""Certificate-bound worker identities and CPU pools that only a remote agent can operate."""
from alembic import op
import sqlalchemy as sa

revision = "0032"
down_revision = "0031"
branch_labels = None
depends_on = None

DISPATCH_GUARD = """
    CREATE OR REPLACE FUNCTION tensorramp_agent_dispatch_guard() RETURNS trigger LANGUAGE plpgsql AS $$
    DECLARE d dispatches%ROWTYPE;
    BEGIN
        SELECT * INTO d FROM dispatches WHERE id = NEW.id;
        {pool}
        IF d.agent_id IS NOT NULL AND d.state IN ('claimed', 'acknowledged') THEN
            PERFORM 1 FROM worker_agent_bindings b
            JOIN worker_credentials c ON c.worker_id = b.agent_id
            WHERE b.agent_id = d.agent_id AND b.worker_id = d.worker_id
              AND c.revoked_at IS NULL AND c.expires_at > clock_timestamp(){identity};
            IF NOT FOUND THEN
                RAISE EXCEPTION 'worker dispatch authority expired' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NULL;
    END;
    $$;
"""
LEASE_GUARD = """
    CREATE OR REPLACE FUNCTION tensorramp_agent_lease_guard() RETURNS trigger LANGUAGE plpgsql AS $$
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
                        AND c.revoked_at IS NULL AND c.expires_at>clock_timestamp(){identity}
                  )
            ) THEN
                RAISE EXCEPTION 'worker lease authority expired' USING ERRCODE='23514';
            END IF;
        END IF;
        RETURN NULL;
    END;
    $$;
"""
# A pool operated by a remote agent may only be served by that agent, never by the local supervisor.
POOL = """
        IF d.state IN ('claimed', 'acknowledged') AND EXISTS (
            SELECT 1 FROM local_cpu_pools p WHERE p.worker_id = d.worker_id
            AND p.agent_id IS NOT NULL AND p.agent_id IS DISTINCT FROM d.agent_id
        ) THEN
            RAISE EXCEPTION 'dispatch belongs to a remote worker agent' USING ERRCODE='23514';
        END IF;
"""
IDENTITY = "\n              AND tensorramp_agent_identity_live(b.agent_id)"


def upgrade():
    op.create_table(
        "worker_identities",
        sa.Column("agent_id", sa.String(36), sa.ForeignKey("worker_agents.id"), primary_key=True),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("invitation_hash", sa.String(64), nullable=False),
        sa.Column("invitation_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("invitation_used_at", sa.DateTime(timezone=True)),
        sa.Column("confirmed_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("generation > 0 AND length(invitation_hash) = 64", name="worker_identity_values"),
        sa.CheckConstraint("confirmed_at IS NULL OR invitation_used_at IS NOT NULL", name="worker_identity_order"),
    )
    op.create_table(
        "worker_certificates",
        sa.Column("fingerprint", sa.String(64), primary_key=True),
        sa.Column("agent_id", sa.String(36), sa.ForeignKey("worker_identities.agent_id"), nullable=False),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("serial", sa.String(40), nullable=False, unique=True),
        sa.Column("public_key_sha256", sa.String(64), nullable=False),
        sa.Column("certificate", sa.Text(), nullable=False),
        sa.Column("not_after", sa.DateTime(timezone=True), nullable=False),
        sa.Column("issued_at", sa.DateTime(timezone=True), server_default=sa.text("clock_timestamp()"), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("generation > 0 AND length(fingerprint) = 64 AND length(public_key_sha256) = 64",
                           name="worker_certificate_values"),
    )
    op.create_index("ix_worker_certificates_agent", "worker_certificates", ["agent_id", "generation"])
    op.add_column("local_cpu_pools", sa.Column("agent_id", sa.String(36), sa.ForeignKey("worker_identities.agent_id")))
    op.create_unique_constraint("local_cpu_pool_agent_unique", "local_cpu_pools", ["agent_id"])
    # No socket: the control plane has no way to reach a remote agent's container runtime.
    op.create_check_constraint("local_cpu_pool_remote_socket", "local_cpu_pools", "agent_id IS NULL OR socket = ''")
    op.execute("""
        CREATE FUNCTION tensorramp_worker_certificate_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' OR OLD.revoked_at IS NOT NULL OR NEW.revoked_at IS NULL
               OR (to_jsonb(NEW) - 'revoked_at') IS DISTINCT FROM (to_jsonb(OLD) - 'revoked_at') THEN
                RAISE EXCEPTION 'worker certificates can only be revoked' USING ERRCODE='23514';
            END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER worker_certificate_guard BEFORE UPDATE OR DELETE ON worker_certificates
        FOR EACH ROW EXECUTE FUNCTION tensorramp_worker_certificate_guard();
        CREATE FUNCTION tensorramp_agent_identity_live(agent varchar) RETURNS boolean LANGUAGE sql AS $$
            SELECT NOT EXISTS (SELECT 1 FROM worker_identities i WHERE i.agent_id = agent)
                OR EXISTS (SELECT 1 FROM worker_identities i JOIN worker_certificates c
                    ON c.agent_id = i.agent_id AND c.generation = i.generation
                    WHERE i.agent_id = agent AND i.confirmed_at IS NOT NULL AND i.revoked_at IS NULL
                      AND c.revoked_at IS NULL AND c.not_after > clock_timestamp())
        $$;
    """)
    op.execute(DISPATCH_GUARD.format(pool=POOL, identity=IDENTITY))
    op.execute(LEASE_GUARD.format(identity=IDENTITY))


def downgrade():
    op.execute("""
        DO $$ BEGIN
            IF EXISTS (SELECT 1 FROM worker_identities) OR EXISTS (SELECT 1 FROM local_cpu_pools WHERE agent_id IS NOT NULL) THEN
                RAISE EXCEPTION 'refusing to drop remote worker identities';
            END IF;
        END $$;
    """)
    op.execute(DISPATCH_GUARD.format(pool="", identity=""))
    op.execute(LEASE_GUARD.format(identity=""))
    op.execute("DROP FUNCTION tensorramp_agent_identity_live(varchar)")
    op.drop_constraint("local_cpu_pool_remote_socket", "local_cpu_pools", type_="check")
    op.drop_constraint("local_cpu_pool_agent_unique", "local_cpu_pools", type_="unique")
    op.drop_column("local_cpu_pools", "agent_id")
    op.drop_table("worker_certificates")
    op.drop_table("worker_identities")
    op.execute("DROP FUNCTION tensorramp_worker_certificate_guard()")
