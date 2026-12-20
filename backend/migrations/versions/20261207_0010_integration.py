"""Persist available diagram versions and their source evidence."""

from alembic import op
import sqlalchemy as sa

from app.models.types import BigInt


revision = "20261207_0010"
down_revision = ("20261207_0009", "20261207_0006")
branch_labels = None
depends_on = None


def upgrade():
    if not sa.inspect(op.get_bind()).has_table("diagram_versions"):
        op.create_table(
            "diagram_versions",
            sa.Column("diagram_id", BigInt, sa.ForeignKey("diagrams.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("version", sa.Integer(), primary_key=True),
            sa.Column("title", sa.String(128), nullable=False),
            sa.Column("mermaid_code", sa.Text(), nullable=False),
            sa.Column("node_mapping_json", sa.JSON(), nullable=True),
            sa.Column("saved_at", sa.DateTime(timezone=True), nullable=False),
        )
    columns = {col["name"] for col in sa.inspect(op.get_bind()).get_columns("diagram_versions")}
    if "code_version" not in columns:
        op.add_column("diagram_versions", sa.Column("code_version", sa.String(64), nullable=True))
    if "generation_json" not in columns:
        op.add_column("diagram_versions", sa.Column("generation_json", sa.JSON(), nullable=True))
    # Only the current row survived before version storage was introduced.
    op.execute("""
        INSERT INTO diagram_versions (diagram_id, version, title, mermaid_code, node_mapping_json, saved_at)
        SELECT d.id, d.version, d.title, d.mermaid_code, d.node_mapping_json, d.created_at FROM diagrams d
        WHERE NOT EXISTS (
            SELECT 1 FROM diagram_versions v WHERE v.diagram_id = d.id AND v.version = d.version
        )
    """)


    op.create_table(
        "source_snapshots",
        sa.Column("project_id", BigInt, sa.ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("index_version", sa.String(64), primary_key=True),
        sa.Column("relative_path", sa.String(512), primary_key=True),
        sa.Column("content", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("source_snapshots")
    op.drop_table("diagram_versions")

