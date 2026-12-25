"""Enforce physical CPU runtime and logical cost invariants."""
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None

RUNTIME_STATES = "runtime_state IS NULL OR runtime_state IN ('pending','created','running','reclaiming','quarantined','terminated')"
IDENTITY = "(runtime_state IS NULL AND container_id IS NULL) OR (runtime_state IS NOT NULL AND device_id IS NULL AND (runtime_state NOT IN ('created','running') OR container_id IS NOT NULL) AND (runtime_state <> 'pending' OR container_id IS NULL) AND (state <> 'released' OR runtime_state = 'terminated'))"
COST = "(tenant_id IS NOT NULL OR estimated_cost_microusd = 0) AND (runtime_state IS NULL OR estimated_cost_microusd = 0)"


def upgrade():
    op.drop_constraint("reservation_runtime_state", "resource_reservations", type_="check")
    op.create_check_constraint("reservation_runtime_state", "resource_reservations", RUNTIME_STATES)
    op.create_check_constraint("reservation_runtime_identity", "resource_reservations", IDENTITY)
    op.create_check_constraint("reservation_cost_scope", "resource_reservations", COST)


def downgrade():
    op.drop_constraint("reservation_cost_scope", "resource_reservations", type_="check")
    op.drop_constraint("reservation_runtime_identity", "resource_reservations", type_="check")
    op.drop_constraint("reservation_runtime_state", "resource_reservations", type_="check")
    op.execute("UPDATE resource_reservations SET runtime_state='created' WHERE runtime_state='running'")
    op.create_check_constraint("reservation_runtime_state", "resource_reservations",
        "runtime_state IS NULL OR runtime_state IN ('pending','created','reclaiming','quarantined','terminated')")
