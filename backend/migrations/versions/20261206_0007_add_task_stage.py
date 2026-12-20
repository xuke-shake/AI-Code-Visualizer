"""Add stage column to analysis_tasks.

Revision ID: 20261206_0007
Revises: 20261130_0006
"""
from alembic import op
import sqlalchemy as sa

revision = "20261206_0007"
down_revision = "20261130_0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("analysis_tasks", sa.Column("stage", sa.String(32), nullable=False, server_default="queued"))


def downgrade() -> None:
    with op.batch_alter_table("analysis_tasks") as batch:
        batch.drop_column("stage")
