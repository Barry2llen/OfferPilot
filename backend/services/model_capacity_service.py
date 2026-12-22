import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from threading import Lock
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from db.engine import DatabaseManager
from db.repositories.model_media_observation import (
    MediaFacts,
    MediaObservationRepository,
)
from schemas.config.base import ContextCompactionConfig
from schemas.model_capacity import (
    BudgetSemantics,
    CapacityDiscovery,
    CapacityLimits,
    CapacitySource,
    DiscoveryStatus,
    ModelMetadataResponse,
)
from schemas.model_metadata import DiscoveryResponse
from schemas.model_provider import ModelConnection, ModelProvider
from schemas.model_selection import ModelSelection
from services.catalog_snapshot import CatalogSnapshot
from services.model_catalog import builtin_provider_id, bundled_snapshot
from services.model_discovery import DiscoveryEndpoint, anthropic_beta
from services.model_facts import ModelFacts
from utils.logger import logger
from utils.model_connection import (
    OPENAI_PROVIDERS,
    request_protocol,
    resolve_model_connection,
    resolve_provider_connection,
    responses_protocol_options,
)

_FRESH_FOR = timedelta(hours=24)
_STALE_FOR = timedelta(days=7)
_DISCOVERY_TIMEOUT = 2.0


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _legacy_fingerprint(selection: ModelSelection, connection: ModelConnection) -> str:
    route = asdict(connection)
    route["base_url"] = (connection.base_url or "").rstrip("/")
    key = (
        1,
        selection.provider.name,
        selection.provider.provider,
        selection.model_name,
        selection.api_mode,
        selection.extra_params,
        selection.thinking.model_dump() if selection.thinking else None,
        route,
    )
    return sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class ResolvedModelCapacity:
    limits: CapacityLimits
    metadata: ModelMetadataResponse
    budget_semantics: BudgetSemantics
    sources: dict[str, CapacitySource]
    discovery_status: DiscoveryStatus
    last_checked_at: datetime | None
    uses_stale_cache: bool
    fallback_context_window_tokens: int | None

    def input_budget(self, output_reserve: int, safety_margin: int) -> int:
        ceilings = []
        if (shared := self.limits.context_window_tokens) is not None:
            ceilings.append(shared - output_reserve)
        if (independent := self.limits.max_input_tokens) is not None:
            ceilings.append(independent)
        if (fallback := self.fallback_context_window_tokens) is not None:
            ceilings.append(fallback - output_reserve)
        return min(ceilings) - safety_margin


class ModelCapacityService:
    def __init__(
        self,
        config: ContextCompactionConfig,
        *,
        snapshot: Callable[[], CatalogSnapshot | None] = bundled_snapshot,
        database: DatabaseManager | None = None,
    ) -> None:
        self.config = config
        self._snapshot = snapshot

        # Short-lived, backend-only observations from the picker. A saved
        # selection owns its own durable cache after creation.
        self._listed: dict[str, tuple[datetime, ModelFacts]] = {}
        # Resolve occurs on every inference and for each row of the model picker.
        # Load these small, route-scoped facts once, outside request transactions.
        self._database = database
        self._media_lock = Lock()
        self._media: dict[tuple[str, str], MediaFacts] = {}
        if database is not None:
            with database.session_scope() as session:
                self._media = MediaObservationRepository(session).load_since(
                    _utc_now() - _STALE_FOR
                )

    def forget_provider(self, provider_name: str) -> None:
        """Mirror the database cascade after deleting a provider instance."""
        with self._media_lock:
            self._media = {
                key: facts
                for key, facts in self._media.items()
                if key[0] != provider_name
            }

    def observe_media(
        self, selection: ModelSelection, kinds: set[str], *, supported: bool
    ) -> None:
        key = (
            selection.provider.name,
            self.fingerprint(selection, selection._prepared_connection),
        )
        with self._media_lock:
            now = _utc_now()
            current = self._media.get(key, {})
            updates = {
                kind: (supported, now)
                for kind in sorted(kinds & {"image", "audio", "video"})
                if kind not in current
                or current[kind][0] != supported
                or now - current[kind][1] > _FRESH_FOR
            }
            if not updates:
                return
            self._media[key] = current | updates
            if self._database is not None:
                try:
                    with self._database.session_scope() as session:
                        MediaObservationRepository(session).store(*key, updates)
                except SQLAlchemyError as error:
                    # Losing a cache write must never replay a successful generation.
                    logger.warning(
                        "Could not save media capabilities ({})", type(error).__name__
                    )

    async def list_models(
        self,
        provider: ModelProvider,
        mode: str,
        *,
        extra_params: Mapping[str, object] | None = None,
    ) -> DiscoveryResponse:
        protocol_options = (
            responses_protocol_options(extra_params or {})
            if mode == "auto" and provider.provider.lower() in OPENAI_PROVIDERS
            else {}
        )
        draft = ModelSelection.model_validate(
            {
                "provider": provider,
                "model_name": "",
                "api_mode": mode,
                "extra_params": protocol_options,
            }
        )
        connection = resolve_provider_connection(provider)
        endpoint = DiscoveryEndpoint.for_route(provider, connection)
        if endpoint is None:
            return DiscoveryResponse(models=[], status="unsupported")
        checked = _utc_now()
        response, records = await endpoint.list_models()
        for model in response.models:
            record = records[model.id]
            item = draft.model_copy(update={"model_name": model.id})
            key = self.fingerprint(item, connection)
            facts = ModelFacts.from_provider(record, request_protocol(item, connection))
            model.context_window_tokens = facts.limits.context_window_tokens
            if facts.features.model_dump(exclude_none=True, exclude_defaults=True):
                model.features = facts.features
            if key not in self._listed or self._listed[key][0] < checked:
                self._listed[key] = (checked, facts)
        if len(self._listed) > 5000:
            self._listed = dict(
                sorted(self._listed.items(), key=lambda entry: entry[1][0])[-5000:]
            )
        return response

    def _catalog_fields(
        self, selection: ModelSelection, connection: ModelConnection
    ) -> tuple[dict[str, Any], datetime | None]:
        link = selection.catalog_model
        provider = (
            link.provider_id
            if link
            else builtin_provider_id(selection.provider.provider, connection)
        )
        if provider is None or (snapshot := self._snapshot()) is None:
            return {}, None
        model = snapshot.find_model(
            provider, link.model_id if link else selection.model_name
        )
        if model is None:
            return {}, None
        return ModelFacts.from_catalog(
            model, snapshot.price_unit
        ).fields(), snapshot.fetched_at

    @staticmethod
    def _v2_key(selection: ModelSelection, connection: ModelConnection) -> tuple:
        return (
            selection.provider.name,
            selection.provider.provider,
            selection.model_name,
            connection.official_api,
            (connection.base_url or "").rstrip("/"),
            connection.api_key,
            connection.api_version,
            anthropic_beta(selection)
            if selection.provider.provider.lower() == "anthropic"
            else None,
        )

    @classmethod
    def fingerprint(
        cls, selection: ModelSelection, connection: ModelConnection | None = None
    ) -> str:
        connection = connection or resolve_model_connection(selection)
        key = (
            *cls._v2_key(selection, connection),
            request_protocol(selection, connection),
            connection.project,
            connection.organization,
            connection.location,
            connection.vertexai,
            selection.provider.base_url,
        )
        return "v3:" + sha256(json.dumps(key).encode()).hexdigest()

    @classmethod
    def matching_discovery(
        cls, selection: ModelSelection, connection: ModelConnection | None = None
    ) -> CapacityDiscovery | None:
        cached = selection.capacity_discovery
        if cached is None:
            return None
        connection = connection or resolve_model_connection(selection)
        # Earlier Gemini lookups stored budget semantics inferred from model
        # aliases. Keep the observed limits, but resolve the window afresh.
        if connection.official_api == "gemini" and cached.budget_semantics != "unknown":
            cached = cached.model_copy(update={"budget_semantics": "unknown"})
        fingerprint = cls.fingerprint(selection, connection)
        if cached.fingerprint == fingerprint:
            return cached
        # Match older snapshots against the saved settings before applying edits.
        if connection.official_api not in {"anthropic", "gemini"}:
            return None
        old_key = (
            "v2:"
            + sha256(
                json.dumps(cls._v2_key(selection, connection)).encode()
            ).hexdigest()
        )
        if cached.fingerprint in {old_key, _legacy_fingerprint(selection, connection)}:
            return cached.model_copy(update={"fingerprint": fingerprint})
        return None

    @staticmethod
    def _observations(
        cached: CapacityDiscovery | None, now: datetime
    ) -> tuple[dict[str, Any], dict[str, datetime]]:
        fields: dict[str, Any] = {}
        times: dict[str, datetime] = {}
        if cached is not None:
            for key, value in (
                ModelFacts(cached.limits, cached.features).fields().items()
            ):
                observed = cached.field_times.get(key, cached.observed_at)
                if observed is not None and now - observed <= _STALE_FOR:
                    fields[key], times[key] = value, observed
        return fields, times

    def resolve(
        self,
        selection: ModelSelection,
        connection: ModelConnection | None = None,
    ) -> ResolvedModelCapacity:
        connection = connection or resolve_model_connection(selection)
        cached = self.matching_discovery(selection, connection)
        now = _utc_now()
        observed, times = self._observations(cached, now)
        fields, fetched_at = self._catalog_fields(selection, connection)
        sources = {
            k: CapacitySource(kind="catalog", updated_at=fetched_at) for k in fields
        }
        for key, value in observed.items():
            fields[key] = value
            sources[key] = CapacitySource(kind="provider", updated_at=times[key])
        if (legacy := self._legacy_window(selection)) is not None:
            fields["context_window_tokens"] = legacy
            sources["context_window_tokens"] = CapacitySource(kind="legacy")
        for key in CapacityLimits.model_fields:
            if (override := getattr(selection, f"{key}_override")) is not None:
                fields[key] = override
                sources[key] = CapacitySource(kind="override")

        route = selection.provider.name, self.fingerprint(selection, connection)
        for kind, (supported, observed_at) in self._media.get(route, {}).items():
            if now - observed_at <= _STALE_FOR:
                key = f"{kind}_input"
                fields[key] = supported
                sources[key] = CapacitySource(kind="provider", updated_at=observed_at)

        facts = ModelFacts.from_fields(fields)
        limits = facts.limits
        semantics: BudgetSemantics = "unknown"
        if (
            cached
            and cached.budget_semantics == "separate"
            and "max_input_tokens" in times
        ):
            semantics = "separate"
            sources["budget_semantics"] = CapacitySource(
                kind="provider", updated_at=times["max_input_tokens"]
            )
        elif limits.context_window_tokens is not None:
            semantics = "shared"
            sources["budget_semantics"] = sources["context_window_tokens"]

        fallback = None
        if limits.context_window_tokens is None and not (
            semantics == "separate" and limits.max_input_tokens is not None
        ):
            fallback = self.config.default_max_context_tokens
        status: DiscoveryStatus = "not_checked"
        if DiscoveryEndpoint.for_route(selection.provider, connection) is None:
            status = "unsupported"
        elif cached and cached.id_only:
            status = "id_only"
        elif cached:
            status = "available" if cached.available and observed else "unavailable"

        stale = cached is not None and any(
            source.kind == "provider"
            and source.updated_at is not None
            and (
                not cached.available
                or now - source.updated_at > _FRESH_FOR
                or (
                    cached.observed_at is not None
                    and source.updated_at < cached.observed_at
                )
            )
            for source in sources.values()
        )
        capacity_keys = {*CapacityLimits.model_fields, "budget_semantics"}
        return ResolvedModelCapacity(
            limits=limits,
            metadata=ModelMetadataResponse(
                **facts.features.model_dump(),
                sources={k: v for k, v in sources.items() if k not in capacity_keys},
            ),
            budget_semantics=semantics,
            sources={k: v for k, v in sources.items() if k in capacity_keys},
            discovery_status=status,
            last_checked_at=cached.checked_at if cached else None,
            uses_stale_cache=stale,
            fallback_context_window_tokens=fallback,
        )

    def _legacy_window(self, selection: ModelSelection) -> int | None:
        model, provider = selection.model_name, selection.provider
        windows = self.config.model_context_windows
        for key in (
            f"{provider.name}:{model}",
            f"{provider.provider}:{model}",
            f"{provider.provider.lower()}:{model}",
            model,
        ):
            if key in windows:
                return windows[key]
        return None

    async def discover(
        self, selection: ModelSelection, *, force: bool = False
    ) -> CapacityDiscovery | None:
        connection = resolve_model_connection(selection)
        cached = self.matching_discovery(selection, connection)
        checked_at = _utc_now()
        endpoint = DiscoveryEndpoint.for_route(
            selection.provider, connection, anthropic_beta(selection)
        )
        if endpoint is None:
            return None
        fingerprint = self.fingerprint(selection, connection)
        listed = self._listed.get(fingerprint)
        if (
            not force
            and listed
            and (endpoint.kind not in {"anthropic", "google"} or listed[1].fields())
            and checked_at - listed[0] <= timedelta(minutes=2)
            and (not cached or listed[0] > cached.checked_at)
        ):
            observed_at, fresh = listed
            updates = fresh.fields()
            found = True
        elif not force and cached and checked_at - cached.checked_at < _FRESH_FOR:
            return None
        else:
            raw = await endpoint.lookup(selection.model_name, _DISCOVERY_TIMEOUT)
            found = raw is not None
            observed_at = _utc_now()
            updates = (
                ModelFacts.from_provider(
                    raw, request_protocol(selection, connection)
                ).fields()
                if raw
                else {}
            )

        # Missing fields never refresh the observation time of unrelated facts.
        fields, times = self._observations(cached, checked_at)
        for key, value in updates.items():
            fields[key], times[key] = value, observed_at
        merged = ModelFacts.from_fields(fields)
        return CapacityDiscovery(
            fingerprint=fingerprint,
            checked_at=checked_at,
            available=bool(updates),
            id_only=found and not updates,
            observed_at=max(times.values(), default=None),
            limits=merged.limits,
            features=merged.features,
            field_times=times,
            budget_semantics="shared"
            if merged.limits.context_window_tokens
            else "unknown",
        )


__all__ = ["ModelCapacityService", "ResolvedModelCapacity"]
