"""Store versioned positions on aggregated call dependencies."""
from alembic import op
import sqlalchemy as sa


revision = "20261207_0006"
down_revision = "20261030_0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("dependencies", sa.Column("call_sites", sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("dependencies") as batch:
        batch.drop_column("call_sites")
