"""Add a durable outbox for external experiment tracking."""
from alembic import op
import sqlalchemy as sa

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "tracking_outbox",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("event_key", sa.String(200), nullable=False, unique=True),
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), nullable=False),
        sa.Column("result_kind", sa.String(16), nullable=False),
        sa.Column("result_id", sa.String(36), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("payload_sha256", sa.String(64), nullable=False),
        sa.Column("state", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "available_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
        sa.Column("lease_owner", sa.String(36)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("remote_run_id", sa.String(64)),
        sa.Column("delivered_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String(128)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.clock_timestamp(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "result_kind IN ('manual','managed')",
            name="tracking_outbox_result_kind",
        ),
        sa.CheckConstraint(
            "state IN ('pending','leased','delivered','dead')",
            name="tracking_outbox_state",
        ),
        sa.CheckConstraint("attempts >= 0 AND attempts <= 12", name="tracking_outbox_attempts"),
        sa.CheckConstraint(
            "(state = 'leased' AND lease_owner IS NOT NULL AND lease_expires_at IS NOT NULL) "
            "OR (state <> 'leased' AND lease_owner IS NULL AND lease_expires_at IS NULL)",
            name="tracking_outbox_lease",
        ),
        sa.CheckConstraint(
            "(state = 'delivered' AND delivered_at IS NOT NULL AND remote_run_id IS NOT NULL) "
            "OR (state <> 'delivered' AND delivered_at IS NULL)",
            name="tracking_outbox_delivery",
        ),
    )
    op.create_index(
        "ix_tracking_outbox_ready",
        "tracking_outbox",
        ["state", "available_at", "created_at"],
    )
    op.execute("""
        CREATE FUNCTION tensorramp_immutable_tracking_event() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'tracking outbox event identity and payload are immutable'
                    USING ERRCODE = '23514';
            END IF;
            IF
               NEW.id IS DISTINCT FROM OLD.id OR
               NEW.event_key IS DISTINCT FROM OLD.event_key OR
               NEW.job_id IS DISTINCT FROM OLD.job_id OR
               NEW.result_kind IS DISTINCT FROM OLD.result_kind OR
               NEW.result_id IS DISTINCT FROM OLD.result_id OR
               NEW.payload::jsonb IS DISTINCT FROM OLD.payload::jsonb OR
               NEW.payload_sha256 IS DISTINCT FROM OLD.payload_sha256 OR
               NEW.created_at IS DISTINCT FROM OLD.created_at THEN
                RAISE EXCEPTION 'tracking outbox event identity and payload are immutable'
                    USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER tracking_outbox_immutable
        BEFORE UPDATE OR DELETE ON tracking_outbox
        FOR EACH ROW EXECUTE FUNCTION tensorramp_immutable_tracking_event();
    """)


def downgrade():
    op.execute("DROP TRIGGER tracking_outbox_immutable ON tracking_outbox")
    op.execute("DROP FUNCTION tensorramp_immutable_tracking_event()")
    op.drop_index("ix_tracking_outbox_ready", table_name="tracking_outbox")
    op.drop_table("tracking_outbox")
