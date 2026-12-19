from db.models import ContextCompactionSettingsORM
from db.repositories import (
    ContextCompactionSettingsRepository,
    ModelSelectionRepository,
)
from exceptions import ModelSelectionNotFoundError
from schemas.config.base import ContextCompactionConfig
from schemas.context_compaction import (
    CompactionStages,
    ContextCompactionSettingsResponse,
    ContextCompactionSettingsUpdate,
)


class ContextCompactionSettingsService:
    """Schema-facing access to the global auto-compaction model setting."""

    def __init__(
        self,
        settings_repository: ContextCompactionSettingsRepository,
        model_selection_repository: ModelSelectionRepository | None = None,
        config: ContextCompactionConfig | None = None,
    ) -> None:
        self._config = config or ContextCompactionConfig()
        self._settings_repository = settings_repository
        self._model_selection_repository = model_selection_repository

    def get(self) -> ContextCompactionSettingsResponse:
        settings = self._settings_repository.get()
        return self._to_schema(settings)

    def update(
        self, model_selection_id: int | None
    ) -> ContextCompactionSettingsResponse:
        return self.patch(
            ContextCompactionSettingsUpdate(model_selection_id=model_selection_id)
        )

    def patch(
        self, payload: ContextCompactionSettingsUpdate
    ) -> ContextCompactionSettingsResponse:
        model_selection_id = payload.model_selection_id
        if model_selection_id is not None:
            if self._model_selection_repository is None:
                raise RuntimeError(
                    "Model selection repository is required for an update."
                )
            if self._model_selection_repository.get_by_id(model_selection_id) is None:
                raise ModelSelectionNotFoundError(
                    f"Model selection not found: {model_selection_id}"
                )

        return self._to_schema(
            self._settings_repository.patch(payload.model_dump(exclude_unset=True))
        )

    def _to_schema(
        self, settings: ContextCompactionSettingsORM | None
    ) -> ContextCompactionSettingsResponse:
        values = {"historical_attachments": self._config.compact_historical_attachments}
        for key in CompactionStages.model_fields:
            if (value := getattr(settings, key, None)) is not None:
                values[key] = value
        return ContextCompactionSettingsResponse(
            enabled=self._config.enabled,
            model_selection_id=settings.model_selection_id if settings else None,
            **values,
        )
