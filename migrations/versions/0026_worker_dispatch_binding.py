"""Bind enrolled worker agents to inventory for existing durable dispatch."""
from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "worker_agent_bindings",
        sa.Column("agent_id", sa.String(36), sa.ForeignKey("worker_agents.id"), primary_key=True),
        sa.Column("worker_id", sa.String(36), sa.ForeignKey("worker_inventories.worker_id"),
                  nullable=False, unique=True),
    )
    op.add_column("dispatches", sa.Column("agent_id", sa.String(36),
                                          sa.ForeignKey("worker_agents.id")))
    op.execute("""
        CREATE FUNCTION tensorramp_agent_dispatch_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE d dispatches%ROWTYPE;
        BEGIN
            SELECT * INTO d FROM dispatches WHERE id = NEW.id;
            IF d.agent_id IS NOT NULL AND d.state IN ('claimed', 'acknowledged') THEN
                PERFORM 1 FROM worker_agent_bindings b
                JOIN worker_credentials c ON c.worker_id = b.agent_id
                WHERE b.agent_id = d.agent_id AND b.worker_id = d.worker_id
                  AND c.revoked_at IS NULL AND c.expires_at > clock_timestamp();
                IF NOT FOUND THEN
                    RAISE EXCEPTION 'worker dispatch authority expired' USING ERRCODE='23514';
                END IF;
            END IF;
            RETURN NULL;
        END;
        $$;
        CREATE CONSTRAINT TRIGGER agent_dispatch_commit_guard
        AFTER INSERT OR UPDATE ON dispatches DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW EXECUTE FUNCTION tensorramp_agent_dispatch_guard();
    """)


def downgrade():
    op.execute("DROP TRIGGER agent_dispatch_commit_guard ON dispatches")
    op.execute("DROP FUNCTION tensorramp_agent_dispatch_guard()")
    op.drop_column("dispatches", "agent_id")
    op.drop_table("worker_agent_bindings")
