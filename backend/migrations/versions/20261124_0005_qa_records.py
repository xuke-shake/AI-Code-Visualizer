"""Persist evidence-backed project Q&A records.

Revision ID: 20261124_0005
Revises: 20261124_0004
"""
from alembic import op
import sqlalchemy as sa

revision = "20261124_0005"
down_revision = "20261124_0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "qa_records",
        sa.Column("id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), primary_key=True, autoincrement=True),
        sa.Column("project_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("question", sa.Text(), nullable=False), sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("status", sa.String(32), nullable=False), sa.Column("reason", sa.Text()),
        sa.Column("source_revision", sa.String(128)), sa.Column("functions_json", sa.JSON()),
        sa.Column("evidence_json", sa.JSON()), sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_qa_records_project_user_created", "qa_records", ["project_id", "user_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_qa_records_project_user_created", table_name="qa_records")
    op.drop_table("qa_records")
