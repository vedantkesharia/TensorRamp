"""Pair separately registered LoRA and QLoRA comparisons."""
from alembic import op
import sqlalchemy as sa

revision = "0030"
down_revision = "0029"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "experiment_comparison_pairs",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column(
            "lora_comparison_id",
            sa.String(36),
            sa.ForeignKey("experiment_comparisons.id"),
            nullable=False,
        ),
        sa.Column(
            "qlora_comparison_id",
            sa.String(36),
            sa.ForeignKey("experiment_comparisons.id"),
            nullable=False,
        ),
        sa.Column("report_sha256", sa.String(64), nullable=False),
        sa.Column("bundle_sha256", sa.String(64), nullable=False),
        sa.Column("bundle_uri", sa.String(), nullable=False),
        sa.Column("comparison_metadata", sa.JSON(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.CheckConstraint(
            "lora_comparison_id <> qlora_comparison_id",
            name="comparison_pair_distinct_methods",
        ),
        sa.UniqueConstraint("lora_comparison_id", name="comparison_pair_lora_unique"),
        sa.UniqueConstraint("qlora_comparison_id", name="comparison_pair_qlora_unique"),
        sa.CheckConstraint(
            "length(report_sha256) = 64 AND length(bundle_sha256) = 64",
            name="comparison_pair_hash_length",
        ),
    )


def downgrade():
    op.drop_table("experiment_comparison_pairs")
