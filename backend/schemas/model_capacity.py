from datetime import datetime
from typing import Annotated, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from .model_metadata import ModelFeatures

type TokenCapacity = Annotated[int, Field(strict=True, gt=0, le=2_147_483_647)]
type PositiveTokenCount = Annotated[int, Field(strict=True, gt=0)]
type BudgetSemantics = Literal["shared", "separate", "unknown"]
type DiscoveryStatus = Literal[
    "not_checked", "unsupported", "available", "id_only", "unavailable"
]


class ModelCapacityOverrides(BaseModel):
    context_window_tokens_override: TokenCapacity | None = Field(
        default=None,
        description="Shared input and output window override. Null restores automatic resolution. On update, omission preserves the value for the same connection and model.",
        examples=[128_000, None],
    )
    max_input_tokens_override: TokenCapacity | None = Field(
        default=None,
        description="Independent input ceiling override. Null restores automatic resolution. On update, omission preserves the value for the same connection and model.",
        examples=[1_048_576, None],
    )
    max_output_tokens_override: TokenCapacity | None = Field(
        default=None,
        description="Maximum output supported by this model. Null restores discovery. This is not a per-request length.",
        examples=[8192, None],
    )


class CapacityLimits(BaseModel):
    model_config = ConfigDict(frozen=True)

    context_window_tokens: PositiveTokenCount | None = Field(
        default=None, description="Shared input and output window.", examples=[128_000]
    )
    max_input_tokens: PositiveTokenCount | None = Field(
        default=None, description="Independent input ceiling.", examples=[1_048_576]
    )
    max_output_tokens: PositiveTokenCount | None = Field(
        default=None,
        description="Maximum output supported by the generation API.",
        examples=[65_536],
    )


class CapacityDiscovery(BaseModel):
    """Persisted facts from the last successful same-connection discovery."""

    model_config = ConfigDict(frozen=True)

    fingerprint: str
    checked_at: AwareDatetime
    observed_at: AwareDatetime | None = None
    available: bool
    id_only: bool = False
    limits: CapacityLimits = Field(default_factory=CapacityLimits)
    budget_semantics: BudgetSemantics = "unknown"
    features: ModelFeatures = Field(default_factory=ModelFeatures)
    field_times: dict[str, AwareDatetime] = Field(default_factory=dict)


class CapacitySource(BaseModel):
    model_config = ConfigDict(frozen=True)

    kind: Literal["override", "legacy", "provider", "catalog"] = Field(
        description=(
            "Source of this field, in priority order: saved override, legacy YAML "
            "window, provider observations (including actual media requests), or "
            "the active Models.dev catalog matched "
            "by a confirmed reference or the exact built-in endpoint and model ID."
        ),
        examples=["provider", "catalog"],
    )
    updated_at: datetime | None = Field(
        default=None,
        description="Time of the provider observation or the active Models.dev snapshot's fetched_at, when known.",
        examples=["2026-12-02T00:00:00Z"],
    )


class ModelMetadataResponse(ModelFeatures):
    sources: dict[str, CapacitySource] = Field(
        description="Source by feature or prices.<operation>. Unresolved fields have no entry.",
        examples=[{"image_input": {"kind": "catalog"}}],
    )


class ModelCapacityResponse(CapacityLimits):
    budget_semantics: BudgetSemantics = Field(
        description="Budget semantics of the model and generation API.",
        examples=["shared", "unknown"],
    )
    sources: dict[str, CapacitySource] = Field(
        description="Sources keyed by resolved capacity field or budget_semantics.",
        examples=[{"max_input_tokens": {"kind": "provider"}}],
    )
    discovery_status: DiscoveryStatus = Field(
        description=(
            "Latest lookup status. id_only means the provider returned the model ID "
            "without usable metadata, even when earlier observations are still in use."
        ),
        examples=["available"],
    )
    last_checked_at: datetime | None = Field(
        description="Time of the latest lookup attempt for this connection and model.",
        examples=["2026-12-02T00:00:00Z"],
    )
    uses_stale_cache: bool = Field(
        description="Whether a resolved fact came from an expired provider snapshot.",
        examples=[False],
    )
    fallback_context_window_tokens: int | None = Field(
        description="Conservative shared window used by the budget when capacity or semantics are uncertain.",
        examples=[128_000, None],
    )
    available_input_tokens: int | None = Field(
        description="Estimated Supervisor input hard limit after output reserve and safety margin.",
        examples=[98_000, None],
    )
    trigger_input_tokens: int | None = Field(
        description="Estimated input threshold at which Supervisor blocks for compaction. Null if disabled or unavailable.",
        examples=[88_200, None],
    )
    budget_error: str | None = Field(
        description="Localized configuration error when the Supervisor budget cannot be prepared.",
        examples=[None],
    )
