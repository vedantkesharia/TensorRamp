"""Persist cleanup decisions and outcomes."""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "snapshot_cleanup_runs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("store_id", sa.String(36), sa.ForeignKey("snapshot_stores.id"), nullable=False),
        sa.Column("dry_run", sa.Boolean(), nullable=False),
        sa.Column("grace_seconds", sa.Integer(), nullable=False),
        sa.Column("batch_size", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "snapshot_cleanup_events",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("run_id", sa.String(36), sa.ForeignKey("snapshot_cleanup_runs.id"), nullable=False),
        sa.Column("reservation_id", sa.String(36), sa.ForeignKey("snapshot_reservations.id"), nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("bytes_reclaimed", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("error", sa.String(256)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
    )
    op.execute("""
        CREATE FUNCTION tensorramp_immutable_cleanup_event() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'cleanup event is immutable' USING ERRCODE = '23514';
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER cleanup_event_immutable BEFORE UPDATE OR DELETE ON snapshot_cleanup_events
        FOR EACH ROW EXECUTE FUNCTION tensorramp_immutable_cleanup_event();
    """)


def downgrade():
    op.execute("DROP TRIGGER cleanup_event_immutable ON snapshot_cleanup_events")
    op.execute("DROP FUNCTION tensorramp_immutable_cleanup_event()")
    op.drop_table("snapshot_cleanup_events")
    op.drop_table("snapshot_cleanup_runs")
