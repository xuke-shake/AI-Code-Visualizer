
"""Record task sources, track parse ownership and repair historical stages."""

from alembic import op
import sqlalchemy as sa

revision = "20261207_0009"
down_revision = "20261206_0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("analysis_tasks", sa.Column("source_json", sa.JSON(), nullable=True))
    op.add_column("projects", sa.Column("active_parse_task_id", sa.BigInteger(), nullable=True))
    op.execute("UPDATE analysis_tasks SET stage = 'finished' WHERE status = 'success' AND stage <> 'finished'")
    op.execute(
        "UPDATE analysis_tasks SET stage = 'failed' "
        "WHERE status = 'failed' AND stage NOT IN ('failed', 'timeout', 'interrupted')"
    )


def downgrade() -> None:
    with op.batch_alter_table("projects") as batch:
        batch.drop_column("active_parse_task_id")
    with op.batch_alter_table("analysis_tasks") as batch:
        batch.drop_column("source_json")
