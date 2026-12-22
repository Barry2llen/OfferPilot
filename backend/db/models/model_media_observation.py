from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class ModelMediaObservationORM(Base):
    """What an actual generation request established for one input modality."""

    __tablename__ = "tb_model_media_observation"

    provider_name: Mapped[str] = mapped_column(
        String(255),
        ForeignKey("tb_model_provider.name", ondelete="CASCADE"),
        primary_key=True,
    )
    fingerprint: Mapped[str] = mapped_column(String(80), primary_key=True)
    modality: Mapped[str] = mapped_column(String(8), primary_key=True)
    supported: Mapped[bool] = mapped_column(Boolean, nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


__all__ = ["ModelMediaObservationORM"]
