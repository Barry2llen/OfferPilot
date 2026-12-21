"""Provider observations and user-confirmed directory references."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from schemas.model_provider import CatalogProviderId


class CatalogLink(BaseModel):
    model_config = ConfigDict(extra="forbid")

    provider_id: CatalogProviderId = Field(
        description="Models.dev provider and region selected as a metadata source.",
        examples=["openai"],
    )
    model_id: str = Field(
        min_length=1,
        max_length=512,
        pattern=r"\S",
        description="Exact Models.dev ID. Never substituted for the request ID.",
        examples=["gpt-4.1-mini"],
    )


class Price(BaseModel):
    value: JsonValue = Field(
        description="Published amount or tier schedule. Null denotes variable pricing.",
        examples=[0.0, 1.5, None],
    )
    unit: str = Field(
        description="Published currency and denominator.", examples=["USD/1M tokens"]
    )


class ModelFeatures(BaseModel):
    model_config = ConfigDict(frozen=True)

    image_input: bool | None = Field(
        default=None,
        description="Image input support. Null means unknown.",
        examples=[True, None],
    )
    audio_input: bool | None = Field(
        default=None,
        description="Audio input support. Null means unknown.",
        examples=[False, None],
    )
    video_input: bool | None = Field(
        default=None,
        description="Video input support. Null means unknown.",
        examples=[None],
    )
    reasoning: bool | None = Field(
        default=None,
        description="Reasoning support. Null means unknown.",
        examples=[True],
    )
    tool_call: bool | None = Field(
        default=None,
        description="Tool calling support. Null means unknown.",
        examples=[True],
    )
    prices: dict[str, Price] = Field(
        default_factory=dict,
        description="Price by operation, with original units. Missing keys are unknown.",
        examples=[{"input": {"value": 0, "unit": "USD/token"}}],
    )


class DiscoveredModel(BaseModel):
    context_window_tokens: int | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Shared window explicitly reported by this provider before overrides.",
        examples=[128000],
    )
    features: ModelFeatures | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Provider observations only, without local overrides or catalog fallback.",
        examples=[{"image_input": True, "audio_input": False}],
    )
    id: str = Field(
        description="Exact model ID to use with this connection.",
        examples=["Team/Chat:pilot"],
    )
    name: str | None = Field(
        default=None,
        description="Provider display name, if published.",
        examples=["Team Chat"],
    )


class DiscoveryRequest(BaseModel):
    extra_params: dict[str, JsonValue] = Field(
        default_factory=dict,
        description=(
            "Draft advanced options used to select the protocol in automatic mode. "
            "Discovery always uses the saved connection and credentials."
        ),
        examples=[{"reasoning": {"summary": "auto"}}],
    )


class DiscoveryResponse(BaseModel):
    models: list[DiscoveredModel] = Field(
        description="Distinct request IDs published by the saved connection.",
        examples=[[{"id": "Team/Chat:pilot", "name": None}]],
    )
    status: Literal["complete", "partial", "unsupported", "unavailable"] = Field(
        description="Partial means pagination stopped early. Missing IDs do not imply lack of support.",
        examples=["complete", "partial"],
    )


__all__ = [
    "CatalogLink",
    "DiscoveredModel",
    "DiscoveryRequest",
    "DiscoveryResponse",
    "ModelFeatures",
    "Price",
]
