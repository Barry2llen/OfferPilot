from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

OPENAI_COMPATIBLE_PROVIDERS = {"openai compatible", "openai-compatible"}

type Provider = Literal[
    "OpenAI",
    "Google",
    "Anthropic",
    "DeepSeek",
    "OpenAI Compatible",
]

type CatalogProviderId = Literal[
    "openai",
    "anthropic",
    "google",
    "deepseek",
    "alibaba-cn",
    "alibaba",
    "moonshotai-cn",
    "moonshotai",
    "zhipuai",
    "zai",
    "siliconflow-cn",
    "siliconflow",
    "openrouter",
]


class ModelProvider(BaseModel):
    provider: Provider | str
    name: str
    base_url: str | None = None
    api_key: str | None = None
    catalog_provider_id: CatalogProviderId | None = None


@dataclass(frozen=True, slots=True)
class ModelConnection:
    """The provider route used by a prepared generation request."""

    base_url: str | None
    api_key: str | None = field(repr=False)
    official_api: Literal["openai", "anthropic", "gemini", "deepseek"] | None = None
    api_version: str | None = None
    vertexai: bool | None = None
    project: str | None = None
    location: str | None = None
    organization: str | None = None
    output_version: str | None = None
    default_stream_usage: bool = False


class ModelProviderCreate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "provider": "DeepSeek",
                    "name": "default-deepseek",
                    "base_url": None,
                    "api_key": "sk-deepseek-secret",
                }
            ]
        }
    )

    catalog_provider_id: CatalogProviderId | None = Field(
        default=None,
        description="Optional Models.dev provider used only for model search and reference information.",
        examples=["deepseek"],
    )
    provider: Provider = Field(
        description="Model provider type.",
        examples=["OpenAI"],
    )
    name: str = Field(
        description="Model provider configuration name used as a reference key for model selections.",
        examples=["default-openai"],
    )
    base_url: str | None = Field(
        default=None,
        description="Provider API URL. Usually required for OpenAI Compatible providers; DeepSeek uses its official default when omitted.",
        examples=["https://api.example.com/v1"],
    )
    api_key: str | None = Field(
        default=None,
        description=(
            "API key for this connection. Only an OpenAI connection using the official "
            "endpoint can fall back to OPENAI_API_KEY. Responses never expose the key in plaintext."
        ),
        examples=["sk-local-secret"],
    )


class ModelProviderUpdate(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "provider": "DeepSeek",
                    "base_url": None,
                    "api_key": None,
                }
            ]
        }
    )

    catalog_provider_id: CatalogProviderId | None = Field(
        default=None,
        description="Default model catalog for this connection. Omit to keep it or send null to clear it without changing the connection.",
        examples=["alibaba-cn", None],
    )
    provider: Provider | None = Field(
        default=None,
        description=(
            "New provider type. The current value is kept when omitted. Existing "
            "model selections must remain compatible with the new type."
        ),
        examples=["DeepSeek"],
    )
    base_url: str | None = Field(
        default=None,
        description="New provider-compatible API URL. The current value is kept when omitted and cleared when null is sent.",
        examples=["https://compatible.example.com/v1"],
    )
    api_key: str | None = Field(
        default=None,
        description=(
            "New API key. Omit it to keep the saved key or pass null to clear it. "
            "Only an OpenAI connection using the official endpoint can fall back to OPENAI_API_KEY."
        ),
        examples=["sk-updated-secret"],
    )


class ModelProviderResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "provider": "DeepSeek",
                    "name": "default-deepseek",
                    "base_url": None,
                    "has_api_key": True,
                    "builtin_provider_id": "deepseek",
                }
            ]
        }
    )

    builtin_provider_id: CatalogProviderId | None = Field(
        description=(
            "Built-in preset matching the effective provider route, or null for a custom "
            "route. Independent of the saved catalog preference. Environment URLs and "
            "credentials are not exposed."
        ),
        examples=["deepseek", None],
    )
    catalog_provider_id: CatalogProviderId | None = Field(
        default=None,
        exclude_if=lambda value: value is None,
        description="Default Models.dev catalog for this connection. Omitted if unset.",
        examples=["deepseek"],
    )
    provider: Provider | str = Field(
        description="Model provider type.",
        examples=["OpenAI"],
    )
    name: str = Field(
        description="Model provider configuration name.",
        examples=["default-openai"],
    )
    base_url: str | None = Field(
        default=None,
        description="Provider-compatible API URL.",
        examples=["https://api.example.com/v1"],
    )
    has_api_key: bool = Field(
        description="Whether an API key is configured. The key is never returned in plaintext.",
        examples=[True],
    )


__all__ = [
    "CatalogProviderId",
    "OPENAI_COMPATIBLE_PROVIDERS",
    "ModelProvider",
    "ModelProviderCreate",
    "ModelProviderResponse",
    "ModelProviderUpdate",
    "Provider",
]
