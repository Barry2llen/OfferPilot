from collections.abc import Generator
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from pydantic import ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from agent.compaction import DefaultContextBudgetPolicy
from agent.compaction.budget import model_budget_error
from agent.models.output_limits import configured_output_limit
from db.repositories import (
    ContextCompactionSettingsRepository,
    ModelProviderRepository,
    ModelSelectionRepository,
)
from exceptions import (
    ModelProviderAlreadyExistsError,
    ModelProviderNotFoundError,
    ModelSelectionAlreadyExistsError,
    ModelSelectionNotFoundError,
    ModelSelectionValidationError,
    UnsupportedModelProviderError,
)
from schemas.context_compaction import (
    ContextCompactionSettingsResponse,
    ContextCompactionSettingsUpdate,
)
from schemas.model_capacity import CapacityDiscovery, ModelCapacityResponse
from schemas.model_catalog import ModelCatalogResponse
from schemas.model_metadata import DiscoveryRequest, DiscoveryResponse
from schemas.model_provider import (
    CatalogProviderId,
    ModelConnection,
    ModelProvider,
    ModelProviderCreate,
    ModelProviderResponse,
    ModelProviderUpdate,
)
from schemas.model_selection import (
    ModelSelection,
    ModelSelectionCreate,
    ModelSelectionResponse,
    ModelSelectionUpdate,
)
from services import (
    ContextCompactionSettingsService,
    ModelProviderService,
    ModelSelectionService,
)
from services.model_capacity_service import ModelCapacityService
from services.model_catalog import (
    CatalogRefreshError,
    ModelCatalogService,
    builtin_provider_id,
)
from utils.i18n import localize_error, request_locale, translate
from utils.model_connection import resolve_model_connection, resolve_provider_connection

router = APIRouter(tags=["model-config"])

_ERROR_DETAIL_SCHEMA = {
    "type": "object",
    "properties": {
        "detail": {
            "type": "string",
            "description": "Description of the error.",
        }
    },
    "required": ["detail"],
}


def _error_response(description: str, *, example: str) -> dict:
    return {
        "description": description,
        "content": {
            "application/json": {
                "schema": _ERROR_DETAIL_SCHEMA,
                "example": {"detail": example},
            }
        },
    }


@router.get(
    "/model-catalog",
    response_model=ModelCatalogResponse,
    summary="Read the local model catalog",
    description=(
        "Read application presets and Models.dev reference data without a network request. "
        "The active snapshot also supplies missing capacity limits for exact matches "
        "on built-in endpoints and confirmed directory links. "
        "If no snapshot is readable, presets remain available with empty model lists. "
        "An unknown provider_id returns HTTP 422 with query validation errors."
    ),
    response_description="Local version, provenance, price units and searchable models with release dates by provider.",
)
async def read_model_catalog(
    request: Request,
    provider_id: CatalogProviderId | None = Query(
        None, description="Optional Models.dev provider ID including the region."
    ),
) -> ModelCatalogResponse:
    catalog: ModelCatalogService = request.app.state.model_catalog
    return catalog.view(provider_id)


@router.post(
    "/model-catalog/refresh",
    response_model=ModelCatalogResponse,
    summary="Refresh the model catalog",
    description=(
        "Check Models.dev immediately or join an update in progress. Subsequent "
        "capacity lookups use the updated snapshot without changing saved models. "
        "Keep the last readable version on failure. No model credentials are sent."
    ),
    response_description="The active local catalog after a successful check.",
    responses={
        503: _error_response(
            "The catalog could not be refreshed.",
            example="Model catalog update failed.",
        )
    },
)
async def refresh_model_catalog(request: Request) -> ModelCatalogResponse:
    catalog: ModelCatalogService = request.app.state.model_catalog
    try:
        await catalog.refresh()
    except CatalogRefreshError as error:
        raise HTTPException(
            status_code=503,
            detail=translate("catalogRefreshFailed", request_locale(request)),
        ) from error
    return catalog.view()


def _get_request_db_session(request: Request) -> Generator[Session, None, None]:
    session = request.app.state.database.get_session_factory()()
    try:
        yield session
    finally:
        session.close()


def _provider_response(
    provider: ModelProvider, connection: ModelConnection | None = None
) -> ModelProviderResponse:
    return ModelProviderResponse(
        provider=provider.provider,
        name=provider.name,
        base_url=provider.base_url,
        has_api_key=provider.api_key is not None,
        builtin_provider_id=builtin_provider_id(
            provider.provider, connection or resolve_provider_connection(provider)
        ),
        catalog_provider_id=provider.catalog_provider_id,
    )


def _selection_response(
    selection: ModelSelection,
    request: Request,
) -> ModelSelectionResponse:
    if selection.id is None:
        raise ValueError("Persisted model selection id is required.")

    policy: DefaultContextBudgetPolicy = request.app.state.context_budget_policy
    connection = resolve_model_connection(selection)
    capacity = policy.capacity_service.resolve(selection, connection)
    available_input_tokens = None
    trigger_input_tokens = None
    budget_error = None
    try:
        budget = policy.prepare(selection, connection, capacity)
        available_input_tokens = budget.available_input_tokens
        if policy.config.enabled:
            trigger_input_tokens = budget.trigger_input_tokens
    except ValueError:
        budget_error = localize_error(
            model_budget_error(selection), request_locale(request)
        )

    return ModelSelectionResponse(
        id=selection.id,
        provider=_provider_response(selection.provider, connection),
        model_name=selection.model_name,
        display_name=selection.display_name,
        supports_image_input=selection.supports_image_input,
        api_mode=selection.api_mode,
        thinking=selection.thinking,
        extra_params=selection.extra_params,
        context_window_tokens=(
            capacity.limits.context_window_tokens
            or policy.config.default_max_context_tokens
        ),
        context_window_tokens_override=selection.context_window_tokens_override,
        max_input_tokens_override=selection.max_input_tokens_override,
        max_output_tokens_override=selection.max_output_tokens_override,
        catalog_model=selection.catalog_model,
        metadata=capacity.metadata,
        capacity=ModelCapacityResponse(
            **capacity.limits.model_dump(),
            budget_semantics=capacity.budget_semantics,
            sources=capacity.sources,
            discovery_status=capacity.discovery_status,
            last_checked_at=capacity.last_checked_at,
            uses_stale_cache=capacity.uses_stale_cache,
            fallback_context_window_tokens=capacity.fallback_context_window_tokens,
            available_input_tokens=available_input_tokens,
            trigger_input_tokens=trigger_input_tokens,
            budget_error=budget_error,
        ),
    )


def _validate_selection_output(
    request: Request,
    selection: ModelSelection,
    discovery: CapacityDiscovery | None,
) -> ModelSelection:
    policy: DefaultContextBudgetPolicy = request.app.state.context_budget_policy
    connection = resolve_model_connection(selection)
    if discovery and discovery.fingerprint == policy.capacity_service.fingerprint(
        selection, connection
    ):
        cached = selection.capacity_discovery
        if cached is None or cached.checked_at < discovery.checked_at:
            selection = selection.model_copy(update={"capacity_discovery": discovery})
    capacity = policy.capacity_service.resolve(selection, connection)
    policy.request_output_limit(selection, connection, capacity)
    return selection


def _selection_provider(service: ModelProviderService, name: str) -> ModelProvider:
    provider = service.get_by_name(name)
    if provider is None:
        raise ModelProviderNotFoundError(f"Model provider not found: {name}")
    return provider


def _existing_selection(
    service: ModelSelectionService, selection_id: int
) -> ModelSelection:
    selection = service.get_by_id(selection_id)
    if selection is None:
        raise ModelSelectionNotFoundError(f"Model selection not found: {selection_id}")
    return selection


def _apply_selection_update(
    existing: ModelSelection,
    payload: ModelSelectionUpdate,
    provider: ModelProvider,
) -> ModelSelection:
    options = payload.model_dump(
        exclude_unset=True, exclude={"provider_name", "model_name"}
    )
    for field in ("supports_image_input", "api_mode", "extra_params"):
        if options.get(field) is None:
            options.pop(field, None)
    model_name = payload.model_name or existing.model_name
    same_model = (provider.name, model_name) == (
        existing.provider.name,
        existing.model_name,
    )
    values = existing.model_dump(exclude={"provider", "model_name"})
    if not same_model:
        values.update(
            context_window_tokens_override=None,
            max_input_tokens_override=None,
            max_output_tokens_override=None,
            catalog_model=None,
        )
    values.update(options)
    return ModelSelection(
        provider=provider,
        model_name=model_name,
        capacity_discovery=(
            ModelCapacityService.matching_discovery(existing) if same_model else None
        ),
        **values,
    )


def _commit_or_rollback(session: Session) -> None:
    try:
        session.commit()
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Model provider is still referenced by model selections.",
        ) from error
    except Exception:
        session.rollback()
        raise


@router.get(
    "/model-providers",
    response_model=list[ModelProviderResponse],
    summary="List model providers",
    description="Return configured model provider summaries without exposing API keys.",
    response_description="Returns model providers ordered by name.",
)
async def list_model_providers(
    session: Session = Depends(_get_request_db_session),
) -> list[ModelProviderResponse]:
    service = ModelProviderService(ModelProviderRepository(session))
    return [_provider_response(provider) for provider in service.list_all()]


@router.get(
    "/context-compaction-settings",
    response_model=ContextCompactionSettingsResponse,
    summary="Get context compaction settings",
    description=(
        "Return effective pipeline switches and the optional auto-compaction model selection. A null selection "
        "follows the model selected for the current conversation."
    ),
    response_description="Returns the current context compaction setting.",
)
async def get_context_compaction_settings(
    request: Request,
    session: Session = Depends(_get_request_db_session),
) -> ContextCompactionSettingsResponse:
    service = ContextCompactionSettingsService(
        ContextCompactionSettingsRepository(session),
        ModelSelectionRepository(session),
        request.app.state.config.context_compaction,
    )
    return service.get()


@router.patch(
    "/context-compaction-settings",
    response_model=ContextCompactionSettingsResponse,
    summary="Update context compaction settings",
    description=(
        "Patch individual pipeline switches without changing omitted fields. Set the optional auto-compaction model selection, or pass null to "
        "follow the model selected for the current conversation."
    ),
    response_description="Returns the updated context compaction setting.",
    responses={
        404: _error_response(
            "The requested model selection was not found.",
            example="Model selection not found: 1",
        ),
    },
)
async def update_context_compaction_settings(
    request: Request,
    payload: ContextCompactionSettingsUpdate,
    session: Session = Depends(_get_request_db_session),
) -> ContextCompactionSettingsResponse:
    service = ContextCompactionSettingsService(
        ContextCompactionSettingsRepository(session),
        ModelSelectionRepository(session),
        request.app.state.config.context_compaction,
    )
    try:
        updated = service.patch(payload)
        _commit_or_rollback(session)
        return updated
    except ModelSelectionNotFoundError as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get(
    "/model-providers/{provider_name}",
    response_model=ModelProviderResponse,
    summary="Get model provider details",
    description="Return a model provider summary by name without exposing its API key.",
    response_description="Returns the requested model provider.",
    responses={
        404: _error_response(
            "The requested model provider was not found.",
            example="Model provider not found: default-openai",
        ),
    },
)
async def get_model_provider(
    provider_name: str = Path(
        ...,
        description="Model provider configuration name.",
        examples=["default-openai"],
    ),
    session: Session = Depends(_get_request_db_session),
) -> ModelProviderResponse:
    service = ModelProviderService(ModelProviderRepository(session))
    provider = service.get_by_name(provider_name)
    if provider is None:
        raise HTTPException(
            status_code=404,
            detail=f"Model provider not found: {provider_name}",
        )
    return _provider_response(provider)


@router.post(
    "/model-providers/discover",
    response_model=DiscoveryResponse,
    summary="Discover models on a saved connection",
    description=(
        "Query the saved provider via its native model list and cache matching observations "
        "for selection. The optional request body applies draft protocol options in automatic "
        "mode. No generation or catalog binding is performed. Unsupported, partial or "
        "unavailable discovery never restricts manual model IDs."
    ),
    response_description="Request IDs, names, provider-reported windows and capabilities, and list status. No credentials.",
    responses={
        404: _error_response(
            "Connection not found.", example="Model provider not found: gateway"
        ),
        422: _error_response(
            "Incompatible API mode or invalid protocol options.",
            example="API mode is only supported by OpenAI and OpenAI Compatible providers",
        ),
    },
)
async def discover_provider_models(
    request: Request,
    payload: DiscoveryRequest | None = None,
    provider_name: str = Query(
        ..., description="Saved connection name.", examples=["gateway"]
    ),
    api_mode: Literal["auto", "responses", "chat_completions"] = Query(
        "auto", description="Protocol of the selection being edited.", examples=["auto"]
    ),
    session: Session = Depends(_get_request_db_session),
) -> DiscoveryResponse:
    provider = ModelProviderService(ModelProviderRepository(session)).get_by_name(
        provider_name
    )
    if provider is None:
        raise HTTPException(
            status_code=404, detail=f"Model provider not found: {provider_name}"
        )
    session.rollback()
    policy: DefaultContextBudgetPolicy = request.app.state.context_budget_policy
    try:
        return await policy.capacity_service.list_models(
            provider, api_mode, extra_params=payload.extra_params if payload else None
        )
    except ValidationError as error:
        raise HTTPException(status_code=422, detail=error.errors()[0]["msg"]) from error


@router.post(
    "/model-providers",
    response_model=ModelProviderResponse,
    summary="Create a model provider",
    description="Create a model provider configuration for later model selection references.",
    response_description="Returns the new model provider summary.",
    responses={
        409: _error_response(
            "A model provider with this name already exists.",
            example="Model provider already exists: default-openai",
        ),
        422: _error_response(
            "The provider type is not supported.",
            example="Unsupported provider value: Unknown",
        ),
    },
)
async def create_model_provider(
    payload: ModelProviderCreate,
    session: Session = Depends(_get_request_db_session),
) -> ModelProviderResponse:
    service = ModelProviderService(ModelProviderRepository(session))
    try:
        created = service.create(
            ModelProvider(
                provider=payload.provider,
                name=payload.name,
                base_url=payload.base_url,
                api_key=payload.api_key,
                catalog_provider_id=payload.catalog_provider_id,
            )
        )
        _commit_or_rollback(session)
        return _provider_response(created)
    except ModelProviderAlreadyExistsError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    except UnsupportedModelProviderError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.put(
    "/model-providers/{provider_name}",
    response_model=ModelProviderResponse,
    summary="Update a model provider",
    description=(
        "Update a model provider. Omit api_key to keep it, or pass null to clear it. "
        "Omit catalog_provider_id to preserve model search preferences or send null to clear them. "
        "Provider type changes are rejected when existing model selections have "
        "incompatible API modes, thinking settings, or advanced parameters."
    ),
    response_description="Returns the updated model provider summary.",
    responses={
        404: _error_response(
            "The requested model provider was not found.",
            example="Model provider not found: default-openai",
        ),
        422: _error_response(
            "The provider type is unsupported or incompatible with existing model selections.",
            example=(
                "The provider type is incompatible with existing model selections; "
                "update or remove them first."
            ),
        ),
    },
)
async def update_model_provider(
    payload: ModelProviderUpdate,
    provider_name: str = Path(
        ...,
        description="Model provider configuration name to update.",
        examples=["default-openai"],
    ),
    session: Session = Depends(_get_request_db_session),
) -> ModelProviderResponse:
    service = ModelProviderService(ModelProviderRepository(session))
    existing = service.get_by_name(provider_name)
    if existing is None:
        raise HTTPException(
            status_code=404,
            detail=f"Model provider not found: {provider_name}",
        )

    try:
        updated = service.update(
            ModelProvider(
                provider=payload.provider or existing.provider,
                name=provider_name,
                catalog_provider_id=(
                    payload.catalog_provider_id
                    if "catalog_provider_id" in payload.model_fields_set
                    else existing.catalog_provider_id
                ),
                base_url=(
                    payload.base_url
                    if "base_url" in payload.model_fields_set
                    else existing.base_url
                ),
                api_key=(
                    payload.api_key
                    if "api_key" in payload.model_fields_set
                    else existing.api_key
                ),
            )
        )
        _commit_or_rollback(session)
        return _provider_response(updated)
    except (UnsupportedModelProviderError, ModelSelectionValidationError) as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.delete(
    "/model-providers/{provider_name}",
    status_code=204,
    summary="Delete a model provider",
    description="Delete a model provider. Deletion conflicts while model selections still reference it.",
    response_description="Deleted successfully with no response body.",
    responses={
        404: _error_response(
            "The requested model provider was not found.",
            example="Model provider not found: default-openai",
        ),
        409: _error_response(
            "The provider is still referenced by model selections.",
            example="Model provider is still referenced by model selections.",
        ),
    },
)
async def delete_model_provider(
    request: Request,
    provider_name: str = Path(
        ...,
        description="Model provider configuration name to delete.",
        examples=["default-openai"],
    ),
    session: Session = Depends(_get_request_db_session),
) -> Response:
    service = ModelProviderService(ModelProviderRepository(session))
    try:
        deleted = service.delete(provider_name)
    except IntegrityError as error:
        session.rollback()
        raise HTTPException(
            status_code=409,
            detail="Model provider is still referenced by model selections.",
        ) from error
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Model provider not found: {provider_name}",
        )
    _commit_or_rollback(session)
    request.app.state.context_budget_policy.capacity_service.forget_provider(
        provider_name
    )
    return Response(status_code=204)


@router.get(
    "/model-selections",
    response_model=list[ModelSelectionResponse],
    summary="List model selections",
    description=(
        "Return configured model selections with expanded provider summaries and "
        "resolved context window capacities."
    ),
    response_description="Returns model selections ordered by provider name, model ID, and record ID.",
)
async def list_model_selections(
    request: Request,
    session: Session = Depends(_get_request_db_session),
) -> list[ModelSelectionResponse]:
    service = ModelSelectionService(ModelSelectionRepository(session))
    return [_selection_response(selection, request) for selection in service.list_all()]


@router.get(
    "/model-selections/{selection_id}",
    response_model=ModelSelectionResponse,
    summary="Get model selection details",
    description=(
        "Return a model selection, its provider summary, and its resolved context "
        "window capacity by ID."
    ),
    response_description="Returns the requested model selection.",
    responses={
        404: _error_response(
            "The requested model selection was not found.",
            example="Model selection not found: 1",
        ),
    },
)
async def get_model_selection(
    request: Request,
    selection_id: int = Path(
        ...,
        description="Model selection record ID.",
        examples=[1],
    ),
    session: Session = Depends(_get_request_db_session),
) -> ModelSelectionResponse:
    service = ModelSelectionService(ModelSelectionRepository(session))
    selection = service.get_by_id(selection_id)
    if selection is None:
        raise HTTPException(
            status_code=404,
            detail=f"Model selection not found: {selection_id}",
        )
    return _selection_response(selection, request)


@router.post(
    "/model-selections",
    response_model=ModelSelectionResponse,
    summary="Create a model selection",
    description=(
        "Create a model selection that can be referenced by AI services. "
        "The model_name field is the provider model ID. The optional display_name is for the UI only. "
        "An optional catalog_model links metadata without changing model_name. "
        "Set thinking or a capacity override to null to use automatic resolution. "
        "Output limits are validated against capacity resolved after provider discovery."
    ),
    response_description="Returns the new model selection with its resolved context window capacity.",
    responses={
        404: _error_response(
            "The referenced model provider was not found.",
            example="Model provider not found: missing-provider",
        ),
        409: _error_response(
            "The model ID already exists for this provider.",
            example="Model selection already exists: default-openai/gpt-4o-mini",
        ),
        422: _error_response(
            "Model options are invalid or advanced parameters contain credentials "
            "or application-managed fields.",
            example="Credentials cannot be stored in advanced parameters",
        ),
    },
)
async def create_model_selection(
    request: Request,
    payload: ModelSelectionCreate,
    session: Session = Depends(_get_request_db_session),
) -> ModelSelectionResponse:
    provider_service = ModelProviderService(ModelProviderRepository(session))
    selection_service = ModelSelectionService(ModelSelectionRepository(session))
    policy: DefaultContextBudgetPolicy = request.app.state.context_budget_policy
    try:
        provider = _selection_provider(provider_service, payload.provider_name)
        values = payload.model_dump(exclude={"provider_name"})
        draft = ModelSelection(provider=provider, **values)
        configured_output_limit(draft)
        session.rollback()
        discovery = await policy.capacity_service.discover(draft)
        provider = _selection_provider(provider_service, payload.provider_name)
        created = selection_service.create(
            _validate_selection_output(
                request, ModelSelection(provider=provider, **values), discovery
            )
        )
        _commit_or_rollback(session)
        return _selection_response(created, request)
    except ModelSelectionAlreadyExistsError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ModelProviderNotFoundError as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValidationError as error:
        session.rollback()
        raise HTTPException(
            status_code=422,
            detail="; ".join(
                item["msg"]
                for item in error.errors(include_input=False, include_context=False)
            ),
        ) from error
    except ValueError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.put(
    "/model-selections/{selection_id}",
    response_model=ModelSelectionResponse,
    summary="Update a model selection",
    description=(
        "Update a model selection. Omitted fields keep their current values. "
        "Set display_name to null to show the model ID again. "
        "Set thinking or a capacity override to null to clear it. Moving to another provider connection "
        "or model clears overrides and catalog_model if omitted. Null unlinks the directory reference. "
        "Output limits are validated against capacity resolved after provider discovery."
    ),
    response_description="Returns the updated model selection with its resolved context window capacity.",
    responses={
        404: _error_response(
            "The model selection or referenced provider was not found.",
            example="Model selection not found: 1",
        ),
        409: _error_response(
            "The model ID already exists for this provider.",
            example="Model selection already exists: default-openai/gpt-4o-mini",
        ),
        422: _error_response(
            "Model options are invalid or advanced parameters contain credentials "
            "or application-managed fields.",
            example="Credentials cannot be stored in advanced parameters",
        ),
    },
)
async def update_model_selection(
    request: Request,
    payload: ModelSelectionUpdate,
    selection_id: int = Path(
        ...,
        description="Model selection record ID to update.",
        examples=[1],
    ),
    session: Session = Depends(_get_request_db_session),
) -> ModelSelectionResponse:
    provider_service = ModelProviderService(ModelProviderRepository(session))
    selection_service = ModelSelectionService(ModelSelectionRepository(session))
    policy: DefaultContextBudgetPolicy = request.app.state.context_budget_policy
    try:
        existing = _existing_selection(selection_service, selection_id)
        provider = _selection_provider(
            provider_service, payload.provider_name or existing.provider.name
        )
        draft = _apply_selection_update(existing, payload, provider)
        configured_output_limit(draft)
        session.rollback()
        discovery = await policy.capacity_service.discover(draft)
        existing = _existing_selection(selection_service, selection_id)
        provider = _selection_provider(
            provider_service, payload.provider_name or existing.provider.name
        )
        updated = selection_service.update(
            _validate_selection_output(
                request, _apply_selection_update(existing, payload, provider), discovery
            )
        )
        _commit_or_rollback(session)
        return _selection_response(updated, request)
    except ModelSelectionAlreadyExistsError as error:
        session.rollback()
        raise HTTPException(status_code=409, detail=str(error)) from error
    except (ModelSelectionNotFoundError, ModelProviderNotFoundError) as error:
        session.rollback()
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValidationError as error:
        session.rollback()
        raise HTTPException(
            status_code=422,
            detail="; ".join(
                item["msg"]
                for item in error.errors(include_input=False, include_context=False)
            ),
        ) from error
    except ValueError as error:
        session.rollback()
        raise HTTPException(status_code=422, detail=str(error)) from error


@router.post(
    "/model-selections/{selection_id}/capacity/refresh",
    response_model=ModelSelectionResponse,
    summary="Refresh model capacity",
    description=(
        "Refresh the saved model's capacity and capabilities from supported provider APIs. "
        "Return resolved capacity and discovery status after the lookup, including fallback on failure. "
        "The lookup uses a two-second deadline and preserves saved overrides."
    ),
    response_description="The current model selection and resolved capacity.",
    responses={
        404: _error_response(
            "The model selection was not found.", example="Model selection not found: 1"
        ),
    },
)
async def refresh_model_capacity(
    request: Request,
    selection_id: int = Path(
        ..., description="Model selection record ID.", examples=[1]
    ),
    session: Session = Depends(_get_request_db_session),
) -> ModelSelectionResponse:
    service = ModelSelectionService(ModelSelectionRepository(session))
    policy: DefaultContextBudgetPolicy = request.app.state.context_budget_policy
    capacity_service = policy.capacity_service
    try:
        selection = _existing_selection(service, selection_id)
        session.rollback()
        discovery = await capacity_service.discover(selection, force=True)
        if discovery is not None:
            service.store_discovery(
                selection_id, discovery, capacity_service.fingerprint
            )
            _commit_or_rollback(session)
        return _selection_response(_existing_selection(service, selection_id), request)
    except ModelSelectionNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.delete(
    "/model-selections/{selection_id}",
    status_code=204,
    summary="Delete a model selection",
    description="Delete a model selection.",
    response_description="Deleted successfully with no response body.",
    responses={
        404: _error_response(
            "The requested model selection was not found.",
            example="Model selection not found: 1",
        ),
    },
)
async def delete_model_selection(
    selection_id: int = Path(
        ...,
        description="Model selection record ID to delete.",
        examples=[1],
    ),
    session: Session = Depends(_get_request_db_session),
) -> Response:
    service = ModelSelectionService(ModelSelectionRepository(session))
    deleted = service.delete(selection_id)
    if not deleted:
        raise HTTPException(
            status_code=404,
            detail=f"Model selection not found: {selection_id}",
        )
    _commit_or_rollback(session)
    return Response(status_code=204)


__all__ = ["router"]
