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
    # Issue #9 shipped the same 0007 revision ID with a different DDL.
    if "stage" not in {col["name"] for col in sa.inspect(op.get_bind()).get_columns("analysis_tasks")}:
        op.add_column("analysis_tasks", sa.Column("stage", sa.String(32), nullable=False, server_default="queued"))
    op.add_column("analysis_tasks", sa.Column("retry_of", sa.BigInteger(), nullable=True))
    op.add_column("analysis_tasks", sa.Column("request_json", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("analysis_tasks") as batch:
        batch.drop_column("request_json")
        batch.drop_column("retry_of")
