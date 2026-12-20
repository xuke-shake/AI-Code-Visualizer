from sqlalchemy import ForeignKey, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.models.types import BigInt


class SourceSnapshot(Base):
    __tablename__ = "source_snapshots"

    project_id: Mapped[int] = mapped_column(
        BigInt, ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    index_version: Mapped[str] = mapped_column(String(64), primary_key=True)
    relative_path: Mapped[str] = mapped_column(String(512), primary_key=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
