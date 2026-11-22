"""Add retry_of and request_json to analysis_tasks.

Revision ID: 20261206_0008
Revises: 20261206_0007
"""
from alembic import op
import sqlalchemy as sa

revision = "20261206_0008"
down_revision = "20261206_0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("analysis_tasks", sa.Column("retry_of", sa.BigInteger(), nullable=True))
    op.add_column("analysis_tasks", sa.Column("request_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("analysis_tasks") as batch:
        batch.drop_column("request_json")
        batch.drop_column("retry_of")
