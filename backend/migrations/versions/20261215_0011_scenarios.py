"""Store test scenarios with their source and review history."""

from alembic import op
import sqlalchemy as sa

revision = "20261215_0011"
down_revision = "20261207_0010"
branch_labels = None
depends_on = None


def upgrade():
    key = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
    op.create_table(
        "scenarios",
        sa.Column("id", key, primary_key=True, autoincrement=True),
        sa.Column("project_id", key, sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("source", sa.JSON(), nullable=False),
        sa.Column("fields", sa.JSON(), nullable=False),
        sa.Column("confirmed", sa.Boolean(), nullable=False),
        sa.Column("deleted", sa.Boolean(), nullable=False),
        sa.Column("defect", sa.JSON()),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "fingerprint", name="uq_scenario_project_fingerprint"),
        sqlite_autoincrement=True,
    )


def downgrade():
    op.drop_table("scenarios")
