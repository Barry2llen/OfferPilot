from db.models import ModelSelectionORM
from db.repositories import ModelSelectionRepository
from exceptions import ModelSelectionValidationError
from schemas.model_selection import ModelSelection

from .model_provider_mapping import model_provider_from_orm, provider_to_database_value


class ModelSelectionService:
    """Service for schema-facing model selection operations."""

    def __init__(self, repository: ModelSelectionRepository) -> None:
        self._repository = repository

    def list_all(self) -> list[ModelSelection]:
        return [self._to_schema(selection) for selection in self._repository.list_all()]

    def get_by_id(self, selection_id: int) -> ModelSelection | None:
        selection = self._repository.get_by_id(selection_id)
        if selection is None:
            return None
        return self._to_schema(selection)

    def create(self, selection: ModelSelection) -> ModelSelection:
        created = self._repository.create(self._to_orm(selection))
        return self._to_schema(created)

    def update(self, selection: ModelSelection) -> ModelSelection:
        if selection.id is None:
            raise ModelSelectionValidationError(
                "Model selection id is required for update"
            )

        updated = self._repository.update(self._to_orm(selection))
        return self._to_schema(updated)

    def delete(self, selection_id: int) -> bool:
        return self._repository.delete(selection_id)

    @staticmethod
    def _to_schema(selection: ModelSelectionORM) -> ModelSelection:
        return ModelSelection.model_validate(
            {
                "id": selection.id,
                "provider": model_provider_from_orm(selection.provider),
                "model_name": selection.model_name,
                "supports_image_input": selection.supports_image_input,
                "api_mode": selection.api_mode or "auto",
                "thinking": selection.thinking,
                "extra_params": selection.extra_params or {},
            }
        )

    @staticmethod
    def _to_orm(selection: ModelSelection) -> ModelSelectionORM:
        provider_to_database_value(selection.provider.provider)
        return ModelSelectionORM(
            id=selection.id,
            provider_name=selection.provider.name,
            model_name=selection.model_name,
            supports_image_input=selection.supports_image_input,
            api_mode=selection.api_mode,
            thinking=selection.thinking.model_dump() if selection.thinking else None,
            extra_params=selection.extra_params,
        )


__all__ = ["ModelSelectionService"]
