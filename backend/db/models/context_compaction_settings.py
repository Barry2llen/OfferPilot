from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base
from .model_selection import ModelSelectionORM


class ContextCompactionSettingsORM(Base):
    """Global singleton setting for the optional auto-compaction model."""

    __tablename__ = "tb_context_compaction_settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_tb_context_compaction_settings_singleton"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=1)
    model_selection_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("tb_model_selection.id", ondelete="SET NULL"),
        nullable=True,
    )

    historical_tool_results: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    historical_attachments: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    current_turn: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    auto_compact: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    summary_repair: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    model_selection: Mapped[ModelSelectionORM | None] = relationship(
        lazy="joined",
    )


__all__ = ["ContextCompactionSettingsORM"]
