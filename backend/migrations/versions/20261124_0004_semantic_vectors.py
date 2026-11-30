"""Add persisted semantic vectors to code chunks.

Revision ID: 20261124_0004
Revises: 20261011_0003
"""
from alembic import op
import sqlalchemy as sa

revision = "20261124_0004"
down_revision = "20261011_0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("code_chunks", sa.Column("semantic_vector", sa.Text(), nullable=True))
    op.add_column("code_chunks", sa.Column("index_revision", sa.String(length=128), nullable=True))


def downgrade() -> None:
    op.drop_column("code_chunks", "index_revision")
    op.drop_column("code_chunks", "semantic_vector")
