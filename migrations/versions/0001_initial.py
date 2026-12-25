"""Initial registry and job ledger."""
from alembic import op
import sqlalchemy as sa
revision = '0001'
down_revision = None
branch_labels = None
depends_on = None

def upgrade():
    op.create_table('training_jobs', sa.Column('id', sa.String(36), primary_key=True), sa.Column('idempotency_key', sa.String(128), nullable=False, unique=True), sa.Column('request_hash', sa.String(64), nullable=False), sa.Column('state', sa.String(32), nullable=False), sa.Column('specification', sa.JSON(), nullable=False), sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False))
    op.create_table('model_versions', sa.Column('id', sa.String(36), primary_key=True), sa.Column('reference', sa.String(), nullable=False), sa.Column('revision', sa.String(), nullable=False))
    op.create_table('dataset_versions', sa.Column('id', sa.String(36), primary_key=True), sa.Column('reference', sa.String(), nullable=False), sa.Column('fingerprint', sa.String(), nullable=False))
    op.create_table('experiment_specifications', sa.Column('id', sa.String(36), primary_key=True), sa.Column('job_id', sa.String(36), sa.ForeignKey('training_jobs.id'), nullable=False, unique=True), sa.Column('manifest', sa.JSON(), nullable=False))
    op.create_table('execution_attempts', sa.Column('id', sa.String(36), primary_key=True), sa.Column('job_id', sa.String(36), sa.ForeignKey('training_jobs.id'), nullable=False), sa.Column('state', sa.String(32), nullable=False))
    op.create_table('artifacts', sa.Column('id', sa.String(36), primary_key=True), sa.Column('job_id', sa.String(36), sa.ForeignKey('training_jobs.id'), nullable=False), sa.Column('uri', sa.String(), nullable=False), sa.Column('sha256', sa.String(64), nullable=False))

def downgrade():
    for name in ('artifacts', 'execution_attempts', 'experiment_specifications', 'dataset_versions', 'model_versions', 'training_jobs'):
        op.drop_table(name)
