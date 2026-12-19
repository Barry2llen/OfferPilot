from db.models import ModelProviderORM
from db.repositories import ModelProviderRepository
from exceptions import ModelSelectionValidationError
from schemas.model_provider import ModelProvider
from schemas.model_selection import ModelSelection

from .model_provider_mapping import model_provider_from_orm, provider_to_database_value


class ModelProviderService:
    """Service for schema-facing model provider operations."""

    def __init__(self, repository: ModelProviderRepository) -> None:
        self._repository = repository

    def list_all(self) -> list[ModelProvider]:
        return [
            model_provider_from_orm(provider)
            for provider in self._repository.list_all()
        ]

    def get_by_name(self, name: str) -> ModelProvider | None:
        provider = self._repository.get_by_name(name)
        if provider is None:
            return None
        return model_provider_from_orm(provider)

    def create(self, provider: ModelProvider) -> ModelProvider:
        created = self._repository.create(self._to_orm(provider))
        return model_provider_from_orm(created)

    def update(self, provider: ModelProvider) -> ModelProvider:
        orm_provider = self._to_orm(provider)
        existing = self._repository.get_by_name(provider.name)
        if existing is not None and existing.provider != orm_provider.provider:
            for selection in existing.model_selections:
                try:
                    ModelSelection.model_validate(
                        {
                            "provider": provider,
                            "model_name": selection.model_name,
                            "api_mode": selection.api_mode or "auto",
                            "thinking": selection.thinking,
                            "extra_params": selection.extra_params or {},
                        }
                    )
                except ValueError as error:
                    raise ModelSelectionValidationError(
                        "The provider type is incompatible with existing model "
                        "selections; update or remove them first."
                    ) from error
        updated = self._repository.update(orm_provider)
        return model_provider_from_orm(updated)

    def delete(self, name: str) -> bool:
        return self._repository.delete(name)

    @staticmethod
    def _to_orm(provider: ModelProvider) -> ModelProviderORM:
        return ModelProviderORM(
            name=provider.name,
            provider=provider_to_database_value(provider.provider),
            base_url=provider.base_url,
            api_key=provider.api_key,
            catalog_provider_id=provider.catalog_provider_id,
        )


__all__ = ["ModelProviderService"]
