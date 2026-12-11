"""Add call-site columns to dependencies.

Revision ID: 20261211_0006
Revises: 20261206_0008
"""
from alembic import op
import sqlalchemy as sa

revision = "20261211_0006"
down_revision = "20261206_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("dependencies") as batch:
        batch.add_column(sa.Column("line_number", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("code_snippet", sa.Text(), nullable=True))
        batch.add_column(sa.Column("version", sa.String(64), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dependencies") as batch:
        batch.drop_column("line_number")
        batch.drop_column("code_snippet")
        batch.drop_column("version")
