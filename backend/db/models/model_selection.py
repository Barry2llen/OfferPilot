from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base
from .model_provider import ModelProviderORM


class ModelSelectionORM(Base):
    """ORM model for configured model selections."""

    __tablename__ = "tb_model_selection"
    __table_args__ = (
        UniqueConstraint(
            "provider_name",
            "model_name",
            name="uq_tb_model_selection_provider_name_model_name",
        ),
        CheckConstraint(
            "context_window_tokens_override > 0",
            name="ck_model_selection_context_window_positive",
        ),
        CheckConstraint(
            "max_input_tokens_override > 0",
            name="ck_model_selection_max_input_positive",
        ),
        CheckConstraint(
            "max_output_tokens_override > 0",
            name="ck_model_selection_max_output_positive",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    provider_name: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("tb_model_provider.name"),
        nullable=False,
    )
    model_name: Mapped[str] = mapped_column(String(255), nullable=False)
    display_name: Mapped[str | None] = mapped_column(String(255))
    supports_image_input: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
    )
    api_mode: Mapped[str | None] = mapped_column(String(32), nullable=True)
    thinking: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    extra_params: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    context_window_tokens_override: Mapped[int | None] = mapped_column(Integer)
    max_input_tokens_override: Mapped[int | None] = mapped_column(Integer)
    max_output_tokens_override: Mapped[int | None] = mapped_column(Integer)
    catalog_model: Mapped[dict[str, str] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    capacity_discovery: Mapped[dict[str, Any] | None] = mapped_column(
        JSON(none_as_null=True)
    )

    provider: Mapped[ModelProviderORM] = relationship(
        back_populates="model_selections",
        lazy="joined",
    )


__all__ = ["ModelSelectionORM"]
