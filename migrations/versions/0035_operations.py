"""Named tenants with a version for safe changes, and execution targets that wait for an administrator's approval.

Existing tenants keep their limits and get no name. Existing targets stay approved or withdrawn as they are.
"""
import sqlalchemy as sa
from alembic import op

revision = "0035"
down_revision = "0034"
branch_labels = None
depends_on = None

TENANTS = "string_to_array(current_setting('tensorramp.tenants', true), ',')"
VIEW = f"VIEW tensorramp_console.tenant_quotas AS SELECT t.* FROM public.tenant_quotas t WHERE t.id = ANY({TENANTS})"


def upgrade():
    op.add_column("tenant_quotas", sa.Column("name", sa.String(64)))
    op.add_column("tenant_quotas", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    op.create_index("uq_tenant_quotas_name", "tenant_quotas", ["name"], unique=True)
    op.create_check_constraint("tenant_quota_version", "tenant_quotas", "version >= 1")
    op.execute(f"CREATE OR REPLACE {VIEW}")
    op.alter_column("submission_targets", "approved_at", nullable=True, server_default=None)
    op.add_column("submission_targets", sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("clock_timestamp()")))
    op.execute("UPDATE submission_targets SET checked_at = approved_at")
    op.create_check_constraint("submission_target_withdrawal", "submission_targets", "withdrawn_at IS NULL OR approved_at IS NOT NULL")


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM tenant_quotas WHERE name IS NOT NULL OR version > 1)
           OR EXISTS (SELECT 1 FROM submission_targets WHERE approved_at IS NULL) THEN
            RAISE EXCEPTION 'refusing to drop tenant names, versions or open approvals';
        END IF;
    END $$""")
    op.execute("DROP VIEW IF EXISTS tensorramp_monitoring.console_events")  # made by monitoring_views.sql; older exporters do not know it
    op.drop_constraint("submission_target_withdrawal", "submission_targets")
    op.drop_column("submission_targets", "checked_at")
    op.alter_column("submission_targets", "approved_at", nullable=False, server_default=sa.text("clock_timestamp()"))
    op.execute("DROP VIEW tensorramp_console.tenant_quotas")
    op.drop_constraint("tenant_quota_version", "tenant_quotas")
    op.drop_index("uq_tenant_quotas_name", "tenant_quotas")
    op.drop_column("tenant_quotas", "version")
    op.drop_column("tenant_quotas", "name")
    op.execute(f"CREATE {VIEW}")
