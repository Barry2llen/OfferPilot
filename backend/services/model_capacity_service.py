import asyncio
import json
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
from utils.model_connection import resolve_model_connection

_FRESH_FOR = timedelta(hours=24)
_STALE_FOR = timedelta(days=7)
_DISCOVERY_TIMEOUT = 2.0
_REVIEWED_AT = datetime(2026, 12, 2, tzinfo=UTC)


@dataclass(frozen=True, slots=True)
class _CatalogEntry:
    limits: CapacityLimits
    semantics: BudgetSemantics
    reference: str
    reviewed_at: datetime = _REVIEWED_AT


# Each ID is scoped to the named native API and the generation method this app uses.
_CATALOG = {
    **{
        ("openai", model_id): _CatalogEntry(
            CapacityLimits(
                context_window_tokens=1_050_000,
                max_input_tokens=922_000,
                max_output_tokens=128_000,
            ),
            "shared",
            f"https://developers.openai.com/api/docs/models/{model_id}",
        )
        for model_id in ("gpt-6.2-astra", "gpt-6.2-sol")
    },
    **{
        ("openai", model_id): _CatalogEntry(
            CapacityLimits(context_window_tokens=1_050_000, max_output_tokens=128_000),
            "shared",
            f"https://developers.openai.com/api/docs/models/{model_id}",
        )
        for model_id in (
            "gpt-6.1-terra",
            "gpt-6.1-sol",
            "gpt-6-astra",
            "gpt-6-sol",
            "gpt-6-luna",
        )
    },
    **{
        ("openai", model_id): _CatalogEntry(
            CapacityLimits(context_window_tokens=128_000, max_output_tokens=16_384),
            "shared",
            "https://developers.openai.com/api/docs/models/gpt-4o",
        )
        for model_id in ("gpt-4o-2024-08-06", "gpt-4o-2024-11-20")
    },
    ("openai", "gpt-4o-mini-2024-07-18"): _CatalogEntry(
        CapacityLimits(context_window_tokens=128_000, max_output_tokens=16_384),
        "shared",
        "https://developers.openai.com/api/docs/models/gpt-4o-mini",
    ),
    ("openai", "gpt-4.1-mini-2025-04-14"): _CatalogEntry(
        CapacityLimits(context_window_tokens=1_047_576, max_output_tokens=32_768),
        "shared",
        "https://developers.openai.com/api/docs/models/gpt-4.1-mini",
    ),
    **{
        ("anthropic", model_id): _CatalogEntry(
            CapacityLimits(context_window_tokens=1_000_000, max_output_tokens=128_000),
            "shared",
            f"https://platform.claude.com/docs/en/models/{model_id.removeprefix('claude-')}/overview",
        )
        for model_id in (
            "claude-fable-5-2",
            "claude-mythos-5-2",
            "claude-opus-5-5",
            "claude-sonnet-5-5",
            "claude-haiku-5-5",
        )
    },
    ("anthropic", "claude-haiku-4-5-20251001"): _CatalogEntry(
        CapacityLimits(context_window_tokens=200_000, max_output_tokens=64_000),
        "shared",
        "https://platform.claude.com/docs/en/models/haiku-4-5/overview",
    ),
    # The Google GenAI GenerateContent path uses the regular single-call limit.
    **{
        ("gemini", model_id): _CatalogEntry(
            CapacityLimits(context_window_tokens=1_048_576, max_output_tokens=65_536),
            "shared",
            f"https://aistudio.google.com/docs/models/{model_id}",
        )
        for model_id in (
            "gemini-4-carbon",
            "gemini-4-neon",
            "gemini-4-hydrogen",
            "gemini-4-argon",
        )
    },
    **{
        ("gemini", model_id): _CatalogEntry(
            CapacityLimits(max_input_tokens=1_048_576, max_output_tokens=65_536),
            "separate",
            f"https://aistudio.google.com/docs/models/{model_id}",
        )
        for model_id in (
            "gemini-3-flash-preview",
            "gemini-3.1-flash-lite",
            "gemini-3.1-pro-preview",
            "gemini-3.5-flash-lite",
            "gemini-3.8-flash",
        )
    },
    **{
        ("deepseek", model_id): _CatalogEntry(
            CapacityLimits(context_window_tokens=1_048_576, max_output_tokens=393_216),
            "shared",
            "https://api-docs.deepseek.com/api/list-models/",
        )
        for model_id in ("deepseek-flash", "deepseek-v4-pro")
    },
}
_ALIASES = {
    ("openai", "gpt-4o"): "gpt-4o-2024-08-06",
    ("openai", "gpt-4o-mini"): "gpt-4o-mini-2024-07-18",
    ("openai", "gpt-4.1-mini"): "gpt-4.1-mini-2025-04-14",
    ("anthropic", "claude-haiku-4-5"): "claude-haiku-4-5-20251001",
    # The Gemini model guide documents this legacy routing alias.
    ("gemini", "gemini-2.5-flash"): "gemini-3.5-flash-lite",
    ("gemini", "gemini-2.5-pro"): "gemini-3.8-flash",
    # Models & Pricing confirms these retired IDs still route to DeepSeek Flash.
    ("deepseek", "deepseek-v4-flash"): "deepseek-flash",
    ("deepseek", "deepseek-v4-flash-vision-exp"): "deepseek-flash",
}


def _catalog_entry(api: str | None, model: str) -> _CatalogEntry | None:
    if api is None:
        return None
    if api == "gemini":
        model = model.removeprefix("models/")
    return _CATALOG.get((api, _ALIASES.get((api, model), model)))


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
    def __init__(self, config: ContextCompactionConfig) -> None:
        self.config = config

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
        catalog = _catalog_entry(connection.official_api, selection.model_name)
        # Gemini 4 discovery may report the long-decode limit. Use the regular
        # output limit whenever the metadata exceeds what this adapter supports.
        max_gemini_output = (
            catalog.limits.max_output_tokens
            if connection.official_api == "gemini"
            and catalog
            and catalog.semantics == "shared"
            else None
        )
        sources: dict[str, CapacitySource] = {}

        def provider_source(key: str) -> None:
            sources[key] = CapacitySource(kind="provider", updated_at=observed)

        def catalog_source(key: str, entry: _CatalogEntry) -> None:
            sources[key] = CapacitySource(kind="catalog", updated_at=entry.reviewed_at)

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
                and not (
                    field == "max_output_tokens"
                    and max_gemini_output is not None
                    and value > max_gemini_output
                )
            ):
                provider_source(field)
                resolved[field] = value
            elif catalog and (value := getattr(catalog.limits, field)) is not None:
                catalog_source(field, catalog)
                resolved[field] = value

        limits = CapacityLimits(**resolved)
        semantics: BudgetSemantics = "unknown"
        if cached_limits and cached_limits.budget_semantics != "unknown":
            semantics = cached_limits.budget_semantics
            provider_source("budget_semantics")
        elif catalog:
            semantics = catalog.semantics
            catalog_source("budget_semantics", catalog)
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
    name = payload.get("name")
    documented = _catalog_entry("gemini", name) if isinstance(name, str) else None
    documented = documented or _catalog_entry("gemini", model)
    return CapacityLimits(
        max_input_tokens=_valid_tokens(payload.get("inputTokenLimit")),
        max_output_tokens=_valid_tokens(payload.get("outputTokenLimit")),
    ), documented.semantics if documented else "unknown"
