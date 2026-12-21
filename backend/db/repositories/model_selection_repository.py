from typing import Any

from sqlalchemy import JSON, ColumnElement, Text, bindparam, cast, or_, select, update
from sqlalchemy.orm import Session, joinedload
from sqlalchemy.orm.attributes import InstrumentedAttribute

from db.models import ModelProviderORM, ModelSelectionORM
from exceptions import (
    ModelProviderNotFoundError,
    ModelSelectionAlreadyExistsError,
    ModelSelectionNotFoundError,
)


def _same_json(
    column: InstrumentedAttribute[dict[str, Any] | None],
    value: dict[str, Any] | None,
) -> ColumnElement[bool]:
    serialized = cast(column, Text)
    if value is None:
        return or_(column.is_(None), serialized == "null")
    return serialized == cast(bindparam(None, value, type_=JSON), Text)


class ModelSelectionRepository:
    """Repository for tb_model_selection CRUD operations."""

    def __init__(self, session: Session) -> None:
        self._session = session

    def list_all(self) -> list[ModelSelectionORM]:
        statement = (
            select(ModelSelectionORM)
            .options(joinedload(ModelSelectionORM.provider))
            .order_by(
                ModelSelectionORM.provider_name.asc(),
                ModelSelectionORM.model_name.asc(),
                ModelSelectionORM.id.asc(),
            )
        )
        return list(self._session.scalars(statement))

    def get_by_id(self, selection_id: int) -> ModelSelectionORM | None:
        statement = (
            select(ModelSelectionORM)
            .options(joinedload(ModelSelectionORM.provider))
            .where(ModelSelectionORM.id == selection_id)
            .execution_options(populate_existing=True)
        )
        return self._session.scalar(statement)

    def create(self, selection: ModelSelectionORM) -> ModelSelectionORM:
        self._ensure_provider_exists(selection.provider_name)
        self._ensure_unique(selection.provider_name, selection.model_name)

        self._session.add(selection)
        self._session.flush()
        self._session.refresh(selection)
        return self.get_by_id(selection.id) or selection

    def update(self, selection: ModelSelectionORM) -> ModelSelectionORM:
        orm_selection = self._session.get(ModelSelectionORM, selection.id)
        if orm_selection is None:
            raise ModelSelectionNotFoundError(
                f"Model selection not found: {selection.id}"
            )

        self._ensure_provider_exists(selection.provider_name)
        self._ensure_unique(
            selection.provider_name,
            selection.model_name,
            exclude_id=orm_selection.id,
        )

        orm_selection.provider_name = selection.provider_name
        orm_selection.model_name = selection.model_name
        orm_selection.display_name = selection.display_name
        orm_selection.supports_image_input = selection.supports_image_input
        orm_selection.api_mode = selection.api_mode
        orm_selection.thinking = selection.thinking
        orm_selection.extra_params = selection.extra_params
        orm_selection.context_window_tokens_override = (
            selection.context_window_tokens_override
        )
        orm_selection.max_input_tokens_override = selection.max_input_tokens_override
        orm_selection.max_output_tokens_override = selection.max_output_tokens_override
        orm_selection.catalog_model = selection.catalog_model
        orm_selection.capacity_discovery = selection.capacity_discovery
        self._session.flush()
        self._session.refresh(orm_selection)
        return self.get_by_id(orm_selection.id) or orm_selection

    def store_discovery(
        self,
        selection: ModelSelectionORM,
        discovery: dict[str, Any],
    ) -> bool:
        statement = update(ModelSelectionORM).where(
            ModelSelectionORM.id == selection.id,
            ModelSelectionORM.provider_name == selection.provider_name,
            ModelSelectionORM.model_name == selection.model_name,
            ModelSelectionORM.api_mode == selection.api_mode,
            _same_json(ModelSelectionORM.extra_params, selection.extra_params),
            _same_json(ModelSelectionORM.thinking, selection.thinking),
            _same_json(
                ModelSelectionORM.capacity_discovery, selection.capacity_discovery
            ),
            select(ModelProviderORM.name)
            .where(
                ModelProviderORM.name == selection.provider_name,
                ModelProviderORM.provider == selection.provider.provider,
                ModelProviderORM.base_url == selection.provider.base_url,
                ModelProviderORM.api_key == selection.provider.api_key,
            )
            .exists(),
        )
        return (
            self._session.scalar(
                statement.values(capacity_discovery=discovery).returning(
                    ModelSelectionORM.id
                )
            )
            is not None
        )

    def delete(self, selection_id: int) -> bool:
        orm_selection = self._session.get(ModelSelectionORM, selection_id)
        if orm_selection is None:
            return False

        self._session.delete(orm_selection)
        self._session.flush()
        return True

    def _ensure_provider_exists(self, provider_name: str) -> None:
        if self._session.get(ModelProviderORM, provider_name) is None:
            raise ModelProviderNotFoundError(
                f"Model provider not found: {provider_name}"
            )

    def _ensure_unique(
        self,
        provider_name: str,
        model_name: str,
        exclude_id: int | None = None,
    ) -> None:
        statement = select(ModelSelectionORM).where(
            ModelSelectionORM.provider_name == provider_name,
            ModelSelectionORM.model_name == model_name,
        )
        existing = self._session.scalar(statement)
        if existing is None:
            return
        if exclude_id is not None and existing.id == exclude_id:
            return

        raise ModelSelectionAlreadyExistsError(
            f"Model selection already exists: {provider_name}/{model_name}"
        )


__all__ = ["ModelSelectionRepository"]
