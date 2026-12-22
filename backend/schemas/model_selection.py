import re
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    field_validator,
    model_validator,
)

from .model_capacity import (
    CapacityDiscovery,
    ModelCapacityOverrides,
    ModelCapacityResponse,
    ModelMetadataResponse,
)
from .model_metadata import CatalogLink
from .model_provider import (
    OPENAI_COMPATIBLE_PROVIDERS,
    ModelConnection,
    ModelProvider,
    ModelProviderResponse,
)

CHAT_COMPLETIONS_OUTPUT_LIMIT_FIELD = "chat_completions_output_limit_field"
_EXTRA_PARAMS_DESCRIPTION = (
    "Advanced model options and additional provider request body parameters. "
    "For OpenAI Compatible models, chat_completions_output_limit_field selects "
    "max_tokens or max_completion_tokens for Chat Completions. Omit it or set "
    "it to null for automatic selection. Credential aliases (including camelCase "
    "token, password, and API key fields) at any nesting level and "
    "application-managed request fields are rejected."
)


class ThinkingSettings(BaseModel):
    type: Literal["effort", "level", "budget", "deepseek", "adaptive"] = Field(
        description="Provider-specific thinking control.", examples=["effort"]
    )
    value: str | int | None = Field(
        default=None,
        description="Thinking value, or null for the provider default.",
        examples=["high"],
    )
    max_tokens: int | None = Field(
        default=None,
        description="Output token limit required by Anthropic budget mode.",
        examples=[8192],
    )


def validate_model_options(
    provider: str,
    api_mode: str,
    thinking: ThinkingSettings | None,
    extra: dict[str, Any],
) -> None:
    provider = provider.lower()
    if provider not in {"openai", *OPENAI_COMPATIBLE_PROVIDERS} and api_mode != "auto":
        raise ValueError(
            "API mode is only supported by OpenAI and OpenAI Compatible providers"
        )
    allowed = {
        "openai": {"effort"},
        "openai compatible": {"effort"},
        "openai-compatible": {"effort"},
        "google": {"level", "budget"},
        "deepseek": {"deepseek"},
        "anthropic": {"adaptive", "budget"},
    }
    if thinking:
        if thinking.type not in allowed.get(provider, set()):
            raise ValueError("Thinking control is not supported by this provider")
        value = thinking.value
        values = {
            "effort": {"none", "minimal", "low", "medium", "high", "xhigh", "max"},
            "level": {"minimal", "low", "medium", "high"},
            "deepseek": {"disabled", "low", "high", "max"},
            "adaptive": {"low", "medium", "high", "xhigh", "max"},
        }
        if thinking.type == "budget":
            if value is not None and (
                type(value) is not int
                or value < (1024 if provider == "anthropic" else -1)
            ):
                raise ValueError("Invalid thinking token budget")
            if provider == "anthropic" and (
                thinking.max_tokens is None
                or thinking.max_tokens <= 1024
                or (value is not None and value >= thinking.max_tokens)
            ):
                raise ValueError(
                    "Anthropic budget requires max_tokens greater than the budget"
                )
        elif value is not None and value not in values[thinking.type]:
            raise ValueError("Invalid thinking value")
    if CHAT_COMPLETIONS_OUTPUT_LIMIT_FIELD in extra:
        if provider not in OPENAI_COMPATIBLE_PROVIDERS:
            raise ValueError(
                "chat_completions_output_limit_field is only supported for OpenAI Compatible models"
            )
        if extra[CHAT_COMPLETIONS_OUTPUT_LIMIT_FIELD] not in (
            None,
            "max_tokens",
            "max_completion_tokens",
        ):
            raise ValueError(
                "chat_completions_output_limit_field must be max_tokens or max_completion_tokens"
            )
    forbidden = {
        "model",
        "api_key",
        "base_url",
        "messages",
        "input",
        "instructions",
        "tools",
        "tool_choice",
        "stream",
        "streaming",
        "disable_streaming",
        "stream_usage",
        "stream_options",
        "response_format",
        "thinking",
        "thinking_config",
        "thinking_level",
        "thinking_budget",
        "reasoning_effort",
        "extra_body",
        "use_responses_api",
        "use_previous_response_id",
        "model_kwargs",
        "output_version",
        "headers",
        "default_headers",
        "http_client",
        "http_async_client",
        "client",
        "async_client",
        "callbacks",
        "max_retries",
        "timeout",
        "context_window_tokens_override",
        "max_input_tokens_override",
        "max_output_tokens_override",
        "catalog_model",
        "google_api_key",
        "openai_api_key",
    }
    conflicts = forbidden.intersection(extra)
    if conflicts:
        raise ValueError(
            f"Advanced parameters conflict with managed fields: {', '.join(sorted(conflicts))}"
        )
    for key, managed in (
        ("reasoning", {"effort"}),
        ("output_config", {"effort", "format"}),
        ("text", {"format"}),
    ):
        if key in extra:
            if not isinstance(extra[key], dict) or managed.intersection(extra[key]):
                raise ValueError(f"{key} contains managed request fields")
    if (
        provider == "anthropic"
        and thinking
        and thinking.type == "budget"
        and "max_tokens" in extra
    ):
        raise ValueError("max_tokens is managed by the Anthropic budget setting")

    credential_fields = {
        "api_key",
        "apikey",
        "authorization",
        "access_token",
        "auth_token",
        "bearer_token",
        "token",
        "password",
        "passwd",
        "secret_key",
        "client_secret",
        "secret",
        "credentials",
    }
    credential_suffixes = tuple(field.replace("_", "") for field in credential_fields)

    def check_credentials(value: Any) -> None:
        if isinstance(value, dict):
            for key, item in value.items():
                normalized_key = re.sub(r"[^a-z0-9]", "", key.lower())
                if normalized_key.endswith(credential_suffixes):
                    raise ValueError(
                        "Credentials cannot be stored in advanced parameters"
                    )
                check_credentials(item)
        elif isinstance(value, list):
            for item in value:
                check_credentials(item)

    check_credentials(extra)
    if provider == "google" and extra:
        google_extra_params(extra)


def google_extra_params(extra: dict[str, Any]) -> dict[str, Any]:
    from google.genai.types import GenerateContentConfig

    flattened = dict(extra)
    if "generationConfig" in flattened and "generation_config" in flattened:
        raise ValueError("Specify generationConfig only once")
    nested = flattened.pop("generationConfig", None)
    if nested is None:
        nested = flattened.pop("generation_config", {})
    if not isinstance(nested, dict):
        raise ValueError("generationConfig must be an object")
    validated = GenerateContentConfig.model_validate({**flattened, **nested})
    managed = {
        "system_instruction",
        "tools",
        "tool_config",
        "thinking_config",
        "http_options",
        "response_schema",
        "response_json_schema",
        "response_mime_type",
        "automatic_function_calling",
    }
    if managed.intersection(validated.model_fields_set):
        raise ValueError("Google advanced parameters contain managed fields")
    return {name: getattr(validated, name) for name in validated.model_fields_set}


class _ModelSelectionFields(ModelCapacityOverrides):
    catalog_model: CatalogLink | None = Field(
        default=None,
        description="Confirmed metadata source. Omit to preserve for the same model, null to unlink. Does not change routing.",
        examples=[{"provider_id": "openai", "model_id": "gpt-4.1-mini"}, None],
    )
    display_name: str | None = Field(
        default=None,
        max_length=255,
        description=(
            "Optional UI label. The UI falls back to the model ID when unset. "
            "On update, omit to preserve the label or send null or blank text to clear it."
        ),
        examples=["Writing assistant", None],
    )

    @field_validator("display_name")
    @classmethod
    def normalize_display_name(cls, value: str | None) -> str | None:
        return (value or "").strip() or None


class ModelSelection(_ModelSelectionFields):
    _prepared_connection: ModelConnection | None = PrivateAttr(default=None)

    id: int | None = None
    provider: ModelProvider
    model_name: str
    supports_image_input: bool = False
    api_mode: Literal["auto", "responses", "chat_completions"] = "auto"
    thinking: ThinkingSettings | None = None
    extra_params: dict[str, Any] = Field(default_factory=dict)
    capacity_discovery: CapacityDiscovery | None = Field(
        default=None, exclude=True, repr=False
    )

    @model_validator(mode="after")
    def validate_options(self) -> "ModelSelection":
        validate_model_options(
            self.provider.provider, self.api_mode, self.thinking, self.extra_params
        )
        return self


class ModelSelectionCreate(_ModelSelectionFields):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "provider_name": "default-openai",
                    "model_name": "gpt-4o-mini",
                    "display_name": "Writing assistant",
                }
            ]
        }
    )

    provider_name: str = Field(
        description="Configured model provider name corresponding to tb_model_provider.name.",
        examples=["default-openai"],
    )
    model_name: str = Field(
        description="Exact model ID sent to the provider, including any gateway prefix.",
        examples=["gpt-4o-mini"],
    )
    supports_image_input: bool = Field(
        default=False,
        description="Ignored legacy preference retained for compatibility. Input capabilities are detected automatically.",
        deprecated=True,
        examples=[True],
    )
    api_mode: Literal["auto", "responses", "chat_completions"] = Field(
        default="auto", description="OpenAI API protocol.", examples=["responses"]
    )
    thinking: ThinkingSettings | None = Field(
        default=None,
        description="Provider-specific thinking settings; null uses the provider default.",
    )
    extra_params: dict[str, Any] = Field(
        default_factory=dict,
        description=_EXTRA_PARAMS_DESCRIPTION,
        examples=[{"chat_completions_output_limit_field": "max_tokens"}],
    )


class ModelSelectionUpdate(_ModelSelectionFields):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "provider_name": "compatible-main",
                    "model_name": "custom-model",
                    "display_name": "Writing assistant",
                }
            ]
        }
    )

    provider_name: str | None = Field(
        default=None,
        description="New model provider name. The current value is kept when omitted.",
        examples=["compatible-main"],
    )
    model_name: str | None = Field(
        default=None,
        description="New model ID sent to the provider. The current ID is kept when omitted.",
        examples=["custom-model"],
    )
    supports_image_input: bool | None = Field(
        default=None,
        description="Ignored legacy preference retained for compatibility. Omit to preserve the stored value.",
        deprecated=True,
        examples=[False],
    )
    api_mode: Literal["auto", "responses", "chat_completions"] | None = Field(
        default=None, description="OpenAI API protocol."
    )
    thinking: ThinkingSettings | None = Field(
        default=None,
        description=(
            "Provider-specific thinking settings; null clears them and uses the "
            "provider default. The current value is kept when omitted."
        ),
    )
    extra_params: dict[str, Any] | None = Field(
        default=None,
        description=_EXTRA_PARAMS_DESCRIPTION,
        examples=[{"chat_completions_output_limit_field": "max_tokens"}],
    )


class ModelSelectionResponse(_ModelSelectionFields):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "id": 1,
                    "provider": {
                        "provider": "OpenAI",
                        "name": "default-openai",
                        "base_url": None,
                        "builtin_provider_id": "openai",
                        "has_api_key": True,
                    },
                    "model_name": "gpt-4o-mini",
                    "display_name": "Writing assistant",
                    "supports_image_input": True,
                    "context_window_tokens": 128000,
                    "context_window_tokens_override": None,
                    "max_input_tokens_override": None,
                    "metadata": {
                        "image_input": True,
                        "sources": {"image_input": {"kind": "catalog"}},
                    },
                    "capacity": {
                        "context_window_tokens": 128000,
                        "max_input_tokens": None,
                        "max_output_tokens": 16384,
                        "budget_semantics": "shared",
                        "sources": {
                            "context_window_tokens": {"kind": "catalog"},
                            "max_output_tokens": {"kind": "catalog"},
                            "budget_semantics": {"kind": "catalog"},
                        },
                        "discovery_status": "unsupported",
                        "last_checked_at": None,
                        "uses_stale_cache": False,
                        "fallback_context_window_tokens": None,
                        "available_input_tokens": 98000,
                        "trigger_input_tokens": 83300,
                        "budget_error": None,
                    },
                }
            ]
        }
    )

    id: int = Field(description="Model selection record ID.", examples=[1])
    provider: ModelProviderResponse = Field(
        description="Expanded model provider configuration summary."
    )
    model_name: str = Field(
        description="Exact model ID sent to the provider.", examples=["gpt-4o-mini"]
    )
    supports_image_input: bool = Field(
        description="Stored legacy value. Use metadata.image_input for the automatically detected capability.",
        deprecated=True,
        examples=[True],
    )
    context_window_tokens: int = Field(
        description="Legacy numeric projection of the shared window or global default. Use capacity for the actual constraints and input budget.",
        examples=[128000],
        deprecated=True,
    )
    metadata: ModelMetadataResponse = Field(
        description="Effective input modalities, reasoning, tool support and price sources for this connection.",
        examples=[
            {
                "image_input": True,
                "audio_input": None,
                "video_input": False,
                "sources": {},
            }
        ],
    )
    capacity: ModelCapacityResponse = Field(
        description=(
            "Resolved capacity and Supervisor budget. Missing limits can come from "
            "Models.dev via a confirmed link or exact built-in match. Custom "
            "gateway search preferences and display names do not affect capacity."
        )
    )
    api_mode: Literal["auto", "responses", "chat_completions"] = Field(
        default="auto", description="OpenAI API protocol."
    )
    thinking: ThinkingSettings | None = Field(
        default=None,
        description="Provider-specific thinking settings; null uses the provider default.",
    )
    extra_params: dict[str, Any] = Field(
        default_factory=dict,
        description="Saved advanced options and provider request body parameters.",
        examples=[{"chat_completions_output_limit_field": "max_tokens"}],
    )


__all__ = [
    "CHAT_COMPLETIONS_OUTPUT_LIMIT_FIELD",
    "ModelSelection",
    "ModelSelectionCreate",
    "ModelSelectionResponse",
    "ModelSelectionUpdate",
    "ThinkingSettings",
    "google_extra_params",
    "validate_model_options",
]
