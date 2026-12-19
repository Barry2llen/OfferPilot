from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from schemas.model_provider import CatalogProviderId, Provider


class CatalogPrices(BaseModel):
    # Preserve provider-specific prices, including the original tiers and cache rates.
    model_config = ConfigDict(extra="allow", strict=True, allow_inf_nan=False)
    __pydantic_extra__: dict[str, JsonValue]

    input: float | None = Field(
        None, ge=0, description="USD per million input tokens.", examples=[0.5]
    )
    output: float | None = Field(
        None, ge=0, description="USD per million output tokens.", examples=[1.5]
    )


class CatalogModel(BaseModel):
    model_config = ConfigDict(strict=True)

    id: str = Field(
        min_length=1,
        description="Exact provider-specific request ID.",
        examples=["deepseek-v4-pro"],
    )
    name: str = Field(
        min_length=1,
        description="Display name in Models.dev.",
        examples=["DeepSeek V4 Pro"],
    )
    release_date: str | None = Field(
        None,
        description="Model release date from Models.dev (YYYY-MM-DD or YYYY-MM). Null if unknown.",
        examples=["2026-03-17", "2025-09"],
    )
    input_modalities: list[str] | None = Field(
        None,
        description="Supported input modalities, or null when unknown.",
        examples=[["text", "image"]],
    )
    output_modalities: list[str] | None = Field(
        None,
        description="Supported output modalities, or null when unknown.",
        examples=[["text"]],
    )
    context: int | None = Field(
        None, ge=0, description="Context window in tokens.", examples=[128000]
    )
    input_limit: int | None = Field(
        None,
        ge=0,
        description="Separate input token limit if published.",
        examples=[96000],
    )
    output_limit: int | None = Field(
        None, ge=0, description="Maximum output tokens.", examples=[8192]
    )
    tool_call: bool | None = Field(
        None, description="Tool calling support. Null means unknown.", examples=[True]
    )
    reasoning: bool | None = Field(
        None, description="Reasoning support. Null means unknown.", examples=[False]
    )
    cost: CatalogPrices | None = Field(
        None,
        description="Original Models.dev prices, including optional tiers. Missing prices are unknown.",
        examples=[{"input": 0, "output": 1}],
    )
    status: str | None = Field(
        None,
        description="Upstream lifecycle label if supplied.",
        examples=["deprecated"],
    )

    @field_validator("release_date", mode="before")
    @classmethod
    def validate_release_date(cls, value: object) -> str | None:
        # Some releases only specify a month. Preserve that precision for display.
        if not isinstance(value, str) or len(value) not in (7, 10):
            return None
        full_date = value + "-01" if len(value) == 7 else value
        try:
            parsed = date.fromisoformat(full_date)
        except ValueError:
            return None
        return value if parsed.isoformat() == full_date else None


class CatalogProvider(BaseModel):
    id: CatalogProviderId = Field(
        description="Models.dev provider ID, including region when applicable.",
        examples=["alibaba-cn"],
    )
    provider: Provider = Field(
        description="Existing OfferPilot connection type.",
        examples=["OpenAI Compatible"],
    )
    base_url: str = Field(
        description="Editable, application-maintained API base URL.",
        examples=["https://api.deepseek.com/v1"],
    )
    models: list[CatalogModel] = Field(
        description="Models in the local snapshot for this provider.", examples=[[]]
    )


class ModelCatalogResponse(BaseModel):
    source: str = Field(
        description="Original source of the catalog and prices.",
        examples=["https://models.dev/api.json"],
    )
    price_unit: Literal["USD/1M tokens"] = Field(
        default="USD/1M tokens",
        description="Currency and base unit of token prices.",
        examples=["USD/1M tokens"],
    )
    version: str | None = Field(
        description="SHA-256 of the normalized catalog, or null when unavailable.",
        examples=[None],
    )
    fetched_at: datetime | None = Field(
        description="Time the active data was retrieved.",
        examples=["2026-12-19T09:12:59Z"],
    )
    checked_at: datetime | None = Field(
        description="Last successful check of the active snapshot.",
        examples=["2026-12-19T09:12:59Z"],
    )
    origin: Literal["bundled", "cache", "previous", "unavailable"] = Field(
        description="Local source used for the current data.", examples=["bundled"]
    )
    auto_update: bool = Field(
        description="Whether background checks are enabled.", examples=[True]
    )
    providers: list[CatalogProvider] = Field(
        description="Available presets and local reference models. Presets work even without model data.",
        examples=[[]],
    )


__all__ = ["CatalogModel", "CatalogPrices", "CatalogProvider", "ModelCatalogResponse"]
