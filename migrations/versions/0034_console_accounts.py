"""Accounts, sessions and audit of the console, jobs submitted through it, and views that show one account only its tenants."""
from alembic import op
import sqlalchemy as sa

revision = "0034"
down_revision = "0033"
branch_labels = None
depends_on = None

VIEWS = "tensorramp_console"
# Every table with rows that belong to a job. The console reads them through views of the same name, see decision 0038.
JOB_TABLES = ("supervised_jobs", "experiment_specifications", "execution_attempts", "managed_checkpoints", "latest_checkpoints",
              "managed_results", "resource_reservations", "dispatches", "scheduling_events", "experiment_results", "experiment_comparisons",
              "job_submissions", "artifacts")
TENANTS = "string_to_array(current_setting('tensorramp.tenants', true), ',')"
MINE = f"SELECT id FROM {VIEWS}.visible_jobs"


def _time(name, **options):
    return sa.Column(name, sa.DateTime(timezone=True), **options)


def upgrade():
    clock = sa.func.clock_timestamp()
    op.create_table(
        "console_accounts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("username", sa.String(64), nullable=False, unique=True),
        sa.Column("password_hash", sa.String(256), nullable=False),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("must_change_password", sa.Boolean(), nullable=False),
        _time("password_changed_at", nullable=False),
        _time("created_at", nullable=False, server_default=clock),
        _time("disabled_at"),
        sa.CheckConstraint("role IN ('administrator','operator','viewer')", name="console_account_role"),
        sa.CheckConstraint("username ~ '^[a-z][a-z0-9._-]{2,63}$'", name="console_account_username"),
        sa.CheckConstraint("password_hash LIKE '$argon2id$%'", name="console_account_hash"),
    )
    op.create_table(
        "console_account_tenants",
        sa.Column("account_id", sa.String(36), sa.ForeignKey("console_accounts.id"), primary_key=True),
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenant_quotas.id"), primary_key=True),
    )
    op.create_table(
        "console_sessions",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("console_accounts.id"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        _time("created_at", nullable=False, server_default=clock),
        _time("last_active_at", nullable=False, server_default=clock),
        _time("expires_at", nullable=False),
        _time("ended_at"),
        sa.Column("end_reason", sa.String(32)),
        sa.CheckConstraint("length(token_hash) = 64 AND expires_at > created_at", name="console_session_values"),
        sa.CheckConstraint("(ended_at IS NULL) = (end_reason IS NULL)", name="console_session_end"),
    )
    op.create_index("ix_console_sessions_account", "console_sessions", ["account_id", "ended_at"])
    op.create_table(
        "console_login_limits",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("failures", sa.Integer(), nullable=False),
        _time("window_started_at", nullable=False),
        _time("blocked_until"),
        sa.CheckConstraint("failures >= 0 AND length(key) = 64", name="console_login_limit_values"),
    )
    op.create_table(
        "console_audit_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(), primary_key=True),
        _time("occurred_at", nullable=False, server_default=clock),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("console_accounts.id")),
        sa.Column("origin", sa.String(16), nullable=False),
        sa.Column("action", sa.String(48), nullable=False),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("reason", sa.String(64)),
        sa.Column("target_id", sa.String(36)),
        sa.Column("tenant_id", sa.String(36)),
        sa.CheckConstraint("origin IN ('browser','command_line') AND outcome IN ('done','refused')", name="console_audit_values"),
    )
    op.create_index("ix_console_audit_target", "console_audit_events", ["target_id"])
    op.create_table(
        "submission_targets",
        sa.Column("group_id", sa.String(36), sa.ForeignKey("supervisor_groups.id"), primary_key=True),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("image_id", sa.String(71), nullable=False),
        sa.Column("workloads", sa.JSON(), nullable=False),
        _time("approved_at", nullable=False, server_default=clock),
        _time("withdrawn_at"),
    )
    op.create_index("uq_submission_targets_active_name", "submission_targets", ["name"], unique=True, postgresql_where=sa.text("withdrawn_at IS NULL"))
    op.create_table(
        "job_submissions",
        sa.Column("job_id", sa.String(36), sa.ForeignKey("training_jobs.id"), primary_key=True),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("console_accounts.id"), nullable=False),
        sa.Column("tenant_id", sa.String(36), sa.ForeignKey("tenant_quotas.id"), nullable=False),
        sa.Column("group_id", sa.String(36), sa.ForeignKey("submission_targets.group_id"), nullable=False),
        sa.Column("workload", sa.String(32), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("retry_of", sa.String(36), sa.ForeignKey("training_jobs.id")),
        _time("submitted_at", nullable=False, server_default=clock),
        sa.CheckConstraint("length(request_hash) = 64 AND retry_of <> job_id", name="job_submission_values"),
    )
    op.create_index("ix_job_submissions_retry", "job_submissions", ["retry_of"])
    op.execute("""
        CREATE FUNCTION tensorramp_console_audit_guard() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION 'console audit events cannot be changed' USING ERRCODE='23514';
        END;
        $$;
        CREATE TRIGGER console_audit_guard BEFORE UPDATE OR DELETE ON console_audit_events
        FOR EACH ROW EXECUTE FUNCTION tensorramp_console_audit_guard();
        CREATE TRIGGER console_audit_truncate_guard BEFORE TRUNCATE ON console_audit_events
        FOR EACH STATEMENT EXECUTE FUNCTION tensorramp_console_audit_guard();
    """)

    # Without the setting tensorramp.tenants these views are empty.
    op.execute(f"CREATE SCHEMA {VIEWS}")
    op.execute(f"""CREATE VIEW {VIEWS}.visible_jobs AS
        SELECT s.job_id AS id FROM public.supervised_jobs s WHERE s.tenant_id = ANY({TENANTS})
        UNION ALL
        -- Registered evidence of manual runs belongs to no tenant and is shown to every signed-in account.
        SELECT j.id FROM public.training_jobs j WHERE j.lease_token = 0 AND current_setting('tensorramp.tenants', true) IS NOT NULL
          AND EXISTS (SELECT 1 FROM public.experiment_results r WHERE r.job_id = j.id)
          AND NOT EXISTS (SELECT 1 FROM public.supervised_jobs s WHERE s.job_id = j.id)""")
    op.execute(f"CREATE VIEW {VIEWS}.training_jobs AS SELECT t.* FROM public.training_jobs t WHERE t.id IN ({MINE})")
    for table in JOB_TABLES:
        columns = "t.*"
        if table == "scheduling_events":  # the job that caused a preemption may belong to somebody else
            columns = "t.id, t.job_id, t.reservation_id, t.kind, CAST(CAST(t.details AS jsonb) - 'requester_job_id' AS json) AS details, t.occurred_at"
        op.execute(f"CREATE VIEW {VIEWS}.{table} AS SELECT {columns} FROM public.{table} t WHERE t.job_id IN ({MINE})")
    others = [column["name"] for column in sa.inspect(op.get_bind()).get_columns("preemption_requests") if column["name"] != "requester_job_id"]
    op.execute(f"""CREATE VIEW {VIEWS}.preemption_requests AS SELECT {", ".join("t." + name for name in others)},
        CASE WHEN t.requester_job_id IN ({MINE}) THEN t.requester_job_id END AS requester_job_id
        FROM public.preemption_requests t WHERE t.victim_job_id IN ({MINE})""")
    op.execute(f"CREATE VIEW {VIEWS}.tenant_quotas AS SELECT t.* FROM public.tenant_quotas t WHERE t.id = ANY({TENANTS})")
    op.execute(f"CREATE VIEW {VIEWS}.tracking_outbox AS SELECT t.* FROM public.tracking_outbox t WHERE t.job_id IS NULL OR t.job_id IN ({MINE})")


def downgrade():
    op.execute("""DO $$ BEGIN
        IF EXISTS (SELECT 1 FROM console_accounts) OR EXISTS (SELECT 1 FROM job_submissions) OR EXISTS (SELECT 1 FROM console_audit_events) THEN
            RAISE EXCEPTION 'refusing to drop console accounts and audit records';
        END IF;
    END $$""")
    op.execute(f"DROP SCHEMA {VIEWS} CASCADE")
    for table in ("job_submissions", "submission_targets", "console_audit_events", "console_login_limits", "console_sessions",
                  "console_account_tenants", "console_accounts"):
        op.drop_table(table)
    op.execute("DROP FUNCTION tensorramp_console_audit_guard()")
