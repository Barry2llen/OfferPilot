import asyncio
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any
from urllib.parse import quote

import httpx

from schemas.config.base import ContextCompactionConfig
from schemas.model_capacity import (
    BudgetSemantics,
    CapacityDiscovery,
    CapacityLimits,
    CapacitySource,
    DiscoveryStatus,
)
from schemas.model_provider import ModelConnection
from schemas.model_selection import ModelSelection
from services.catalog_snapshot import CatalogSnapshot
from services.model_catalog import builtin_provider_id, bundled_snapshot
from utils.model_connection import resolve_model_connection

_FRESH_FOR = timedelta(hours=24)
_STALE_FOR = timedelta(days=7)
_DISCOVERY_TIMEOUT = 2.0


def _valid_tokens(value: Any) -> int | None:
    return value if type(value) is int and 0 < value <= 2_147_483_647 else None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _anthropic_beta_header(selection: ModelSelection) -> str | None:
    betas = selection.extra_params.get("betas")
    if (
        isinstance(betas, list)
        and betas
        and all(isinstance(beta, str) for beta in betas)
    ):
        return ",".join(betas)
    return None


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
    ) -> None:
        self.config = config
        self._snapshot = snapshot

    def _catalog_limits(
        self, selection: ModelSelection, connection: ModelConnection
    ) -> tuple[CapacityLimits | None, datetime | None]:
        provider = builtin_provider_id(selection.provider.provider, connection)
        if provider is None or (snapshot := self._snapshot()) is None:
            return None, None
        model = snapshot.find_model(provider, selection.model_name)
        if model is None:
            return None, None
        return CapacityLimits(
            context_window_tokens=_valid_tokens(model.context),
            max_input_tokens=_valid_tokens(model.input_limit),
            max_output_tokens=_valid_tokens(model.output_limit),
        ), snapshot.fetched_at

    @staticmethod
    def fingerprint(
        selection: ModelSelection, connection: ModelConnection | None = None
    ) -> str:
        connection = connection or resolve_model_connection(selection)
        key = (
            selection.provider.name,
            selection.provider.provider,
            selection.model_name,
            connection.official_api,
            (connection.base_url or "").rstrip("/"),
            connection.api_key,
            connection.api_version,
            _anthropic_beta_header(selection)
            if connection.official_api == "anthropic"
            else None,
        )
        return "v2:" + sha256(json.dumps(key).encode()).hexdigest()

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
        if not cached.fingerprint.startswith("v2:") and (
            cached.fingerprint == _legacy_fingerprint(selection, connection)
        ):
            return cached.model_copy(update={"fingerprint": fingerprint})
        return None

    def resolve(
        self,
        selection: ModelSelection,
        connection: ModelConnection | None = None,
    ) -> ResolvedModelCapacity:
        connection = connection or resolve_model_connection(selection)
        cached = self.matching_discovery(selection, connection)
        now = _utc_now()
        observed = cached.observed_at if cached else None
        cached_limits = cached if observed and now - observed <= _STALE_FOR else None
        catalog, fetched_at = self._catalog_limits(selection, connection)
        sources: dict[str, CapacitySource] = {}

        def provider_source(key: str) -> None:
            sources[key] = CapacitySource(kind="provider", updated_at=observed)

        override_fields = {
            "context_window_tokens": selection.context_window_tokens_override,
            "max_input_tokens": selection.max_input_tokens_override,
        }
        resolved = {}
        for field in CapacityLimits.model_fields:
            if (override := override_fields.get(field)) is not None:
                sources[field] = CapacitySource(kind="override")
                resolved[field] = override
            elif (
                field == "context_window_tokens"
                and (legacy := self._legacy_window(selection)) is not None
            ):
                sources[field] = CapacitySource(kind="legacy")
                resolved[field] = legacy
            elif (
                cached_limits
                and (value := getattr(cached_limits.limits, field)) is not None
            ):
                provider_source(field)
                resolved[field] = value
            elif catalog and (value := getattr(catalog, field)) is not None:
                sources[field] = CapacitySource(kind="catalog", updated_at=fetched_at)
                resolved[field] = value

        limits = CapacityLimits(**resolved)
        semantics: BudgetSemantics = "unknown"
        if cached_limits and cached_limits.budget_semantics != "unknown":
            semantics = cached_limits.budget_semantics
            provider_source("budget_semantics")
        elif limits.context_window_tokens is not None:
            semantics = "shared"
            sources["budget_semantics"] = sources["context_window_tokens"]

        fallback = None
        if limits.context_window_tokens is None and not (
            semantics == "separate" and limits.max_input_tokens is not None
        ):
            fallback = self.config.default_max_context_tokens

        status: DiscoveryStatus = "not_checked"
        if connection.official_api not in {"anthropic", "gemini"}:
            status = "unsupported"
        elif cached:
            status = (
                "available" if cached.available and cached_limits else "unavailable"
            )
        return ResolvedModelCapacity(
            limits,
            semantics,
            sources,
            status,
            cached.checked_at if cached else None,
            bool(
                cached
                and observed
                and (not cached.available or now - observed > _FRESH_FOR)
                and any(source.kind == "provider" for source in sources.values())
            ),
            fallback,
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
        api = connection.official_api
        if api not in {"anthropic", "gemini"} or (
            not force and cached and checked_at - cached.checked_at < _FRESH_FOR
        ):
            return None
        fingerprint = self.fingerprint(selection, connection)
        try:
            limits, semantics = await _fetch_capacity(connection, selection)
        except (httpx.HTTPError, TimeoutError, ValueError):
            limits, semantics = CapacityLimits(), "unknown"
        if any(value is not None for value in limits.model_dump().values()):
            return CapacityDiscovery(
                fingerprint=fingerprint,
                checked_at=checked_at,
                available=True,
                observed_at=_utc_now(),
                limits=limits,
                budget_semantics=semantics,
            )
        return CapacityDiscovery(
            fingerprint=fingerprint,
            checked_at=checked_at,
            available=False,
            observed_at=cached.observed_at if cached else None,
            limits=cached.limits if cached else limits,
            budget_semantics=cached.budget_semantics if cached else "unknown",
        )


async def _fetch_capacity(
    connection: ModelConnection,
    selection: ModelSelection,
) -> tuple[CapacityLimits, BudgetSemantics]:
    key = connection.api_key
    model = selection.model_name
    if connection.official_api == "anthropic":
        if not key:
            raise ValueError("Missing Anthropic credentials")
        headers = {
            "anthropic-version": connection.api_version or "",
            "authorization": f"Bearer {key}",
        }
        if betas := _anthropic_beta_header(selection):
            headers["anthropic-beta"] = betas
        path = f"v1/models/{quote(model, safe='')}"
        base = connection.base_url or "https://api.anthropic.com"
    else:
        if not key:
            raise ValueError("Missing Gemini credentials")
        headers = {"x-goog-api-key": key}
        path = f"{connection.api_version}/models/{quote(model.removeprefix('models/'), safe='')}"
        base = connection.base_url or "https://generativelanguage.googleapis.com"

    async with (
        asyncio.timeout(_DISCOVERY_TIMEOUT),
        httpx.AsyncClient(timeout=_DISCOVERY_TIMEOUT) as client,
    ):
        response = await client.get(f"{base.rstrip('/')}/{path}", headers=headers)
        response.raise_for_status()
        payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Invalid model metadata")
    if connection.official_api == "anthropic":
        return CapacityLimits(
            context_window_tokens=_valid_tokens(payload.get("max_input_tokens")),
            max_output_tokens=_valid_tokens(payload.get("max_tokens")),
        ), "shared"

    methods = payload.get("supportedGenerationMethods")
    if isinstance(methods, list) and "generateContent" not in methods:
        return CapacityLimits(), "unknown"
    return CapacityLimits(
        max_input_tokens=_valid_tokens(payload.get("inputTokenLimit")),
        max_output_tokens=_valid_tokens(payload.get("outputTokenLimit")),
    ), "unknown"


__all__ = ["ModelCapacityService", "ResolvedModelCapacity"]
