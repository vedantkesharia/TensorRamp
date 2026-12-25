"""Durable snapshot reservations and immutable checkpoint history."""
from alembic import op
import sqlalchemy as sa

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "snapshot_stores",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("root", sa.String(), nullable=False, unique=True),
        sa.Column("device", sa.BigInteger(), nullable=False),
        sa.Column("inode", sa.BigInteger(), nullable=False),
    )
    op.create_table(
        "snapshot_reservations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("store_id", sa.String(36), sa.ForeignKey("snapshot_stores.id"), nullable=False),
        sa.Column("uri", sa.String(), nullable=False, unique=True),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.clock_timestamp(), nullable=False),
        sa.Column("bytes_reclaimed", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("last_error", sa.String(256)),
        sa.CheckConstraint("state IN ('staging', 'ready', 'deleting', 'failed', 'deleted')",
                           name="snapshot_reservation_state"),
    )
    op.execute("""
        CREATE FUNCTION tensorramp_snapshot_reference_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE snapshot_state text;
        BEGIN
            SELECT state INTO snapshot_state FROM snapshot_reservations
            WHERE uri = NEW.uri FOR UPDATE;
            IF FOUND AND snapshot_state <> 'ready' THEN
                RAISE EXCEPTION 'snapshot is not available for publication' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER checkpoint_snapshot_reference_guard
        BEFORE INSERT ON managed_checkpoints FOR EACH ROW
        EXECUTE FUNCTION tensorramp_snapshot_reference_guard();
    """)
    op.execute("""
        CREATE FUNCTION tensorramp_artifact_snapshot_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE snapshot_state text;
        BEGIN
            SELECT state INTO snapshot_state FROM snapshot_reservations
            WHERE NEW.uri = uri OR left(NEW.uri, length(uri) + 1) = uri || '/'
            FOR UPDATE;
            IF FOUND AND snapshot_state <> 'ready' THEN
                RAISE EXCEPTION 'snapshot is not available for publication' USING ERRCODE = '23514';
            END IF;
            RETURN NEW;
        END;
        $$;
    """)
    op.execute("""
        CREATE TRIGGER artifact_snapshot_reference_guard
        BEFORE INSERT OR UPDATE OF uri ON artifacts FOR EACH ROW
        EXECUTE FUNCTION tensorramp_artifact_snapshot_guard();
    """)
    op.execute("""
        CREATE TRIGGER checkpoint_metadata_delete_guard
        BEFORE DELETE ON managed_checkpoints FOR EACH ROW
        EXECUTE FUNCTION tensorramp_immutable_checkpoint();
    """)


def downgrade():
    op.execute("DROP TRIGGER checkpoint_metadata_delete_guard ON managed_checkpoints")
    op.execute("DROP TRIGGER artifact_snapshot_reference_guard ON artifacts")
    op.execute("DROP FUNCTION tensorramp_artifact_snapshot_guard()")
    op.execute("DROP TRIGGER checkpoint_snapshot_reference_guard ON managed_checkpoints")
    op.execute("DROP FUNCTION tensorramp_snapshot_reference_guard()")
    op.drop_table("snapshot_reservations")
    op.drop_table("snapshot_stores")
