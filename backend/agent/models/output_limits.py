"""Resolve provider generation limits without changing the saved model selection."""

from copy import deepcopy
from typing import Any

from langchain_anthropic.chat_models import (
    _FALLBACK_MAX_OUTPUT_TOKENS,
    _get_default_model_profile,
)
from langchain_openai.chat_models.base import _model_prefers_responses_api

from schemas.model_provider import ModelConnection
from schemas.model_selection import ModelSelection, google_extra_params
from utils.model_connection import OPENAI_PROVIDERS

_OPENAI_LIMITS = ("max_tokens", "max_completion_tokens", "max_output_tokens")
_ANTHROPIC_LIMITS = ("max_tokens", "max_tokens_to_sample")
_GOOGLE_LIMITS = ("max_output_tokens", "maxOutputTokens")


class OutputLimitError(ValueError):
    """A generation ceiling cannot be applied by the selected adapter."""


def _native_limit_keys(provider: str) -> tuple[str, ...]:
    if provider in OPENAI_PROVIDERS or provider == "deepseek":
        return _OPENAI_LIMITS
    if provider == "anthropic":
        return _ANTHROPIC_LIMITS
    return ()


def _positive_limit(key: str, value: Any) -> int:
    if type(value) is not int or value <= 0:
        raise OutputLimitError(f"{key} must be a positive integer when configured.")
    return value


def configured_output_limit(selection: ModelSelection) -> int | None:
    provider = selection.provider.provider.lower()
    raw = selection.extra_params
    if provider == "google":
        for fields in (raw, raw.get("generationConfig"), raw.get("generation_config")):
            if isinstance(fields, dict):
                for key in _GOOGLE_LIMITS:
                    if fields.get(key) is not None:
                        _positive_limit(key, fields[key])
        params = google_extra_params(raw)
        value = params.get("max_output_tokens")
        return None if value is None else _positive_limit("max_output_tokens", value)
    limits = [
        _positive_limit(key, raw[key])
        for key in _native_limit_keys(provider)
        if raw.get(key) is not None
    ]
    thinking_budget = _anthropic_thinking_budget(selection)
    if thinking_budget is not None:
        assert selection.thinking is not None
        limits.append(
            _positive_limit("thinking.max_tokens", selection.thinking.max_tokens)
        )
        if min(limits) <= thinking_budget:
            raise OutputLimitError(
                "max_tokens must exceed the Anthropic thinking budget."
            )
    # LangChain maps one constructor limit to the selected OpenAI wire protocol.
    # Normalize aliases together so the lowest configured ceiling is honored.
    return min(limits, default=None)


def minimum_output_limit(selection: ModelSelection, connection: ModelConnection) -> int:
    if selection.provider.provider.lower() not in OPENAI_PROVIDERS:
        return 1
    if selection.api_mode == "responses" or (
        selection.api_mode == "auto"
        and (
            connection.output_version == "responses/v1"
            or _model_prefers_responses_api(selection.model_name)
            or any(
                selection.extra_params.get(key) is not None
                for key in (
                    "context_management",
                    "include",
                    "reasoning",
                    "text",
                    "truncation",
                )
            )
        )
    ):
        return 16
    return 1


def main_output_limit(
    selection: ModelSelection,
    connection: ModelConnection,
    reserve: int,
    capability: int | None,
) -> int | None:
    provider = selection.provider.provider.lower()
    explicit = configured_output_limit(selection)
    minimum = minimum_output_limit(selection, connection)
    if explicit is not None:
        limit = explicit
    elif provider == "anthropic":
        profile = _get_default_model_profile(selection.model_name)
        limit = _positive_limit(
            "max_tokens",
            profile.get("max_output_tokens", _FALLBACK_MAX_OUTPUT_TOKENS),
        )
        if capability is not None:
            limit = min(limit, capability)
    elif capability is not None and (
        provider == "google" or _native_limit_keys(provider)
    ):
        limit = min(max(reserve, minimum), capability)
    else:
        # An input estimate cannot establish an accepted wire limit for this model.
        return None
    if limit < minimum:
        raise OutputLimitError(
            f"The output limit must be at least {minimum} for the selected API."
        )
    if capability is not None and limit > capability:
        raise OutputLimitError(
            f"The requested output limit {limit} exceeds the model maximum of {capability}."
        )
    return limit


def provider_extra_params(selection: ModelSelection) -> dict[str, Any]:
    provider = selection.provider.provider.lower()
    limit = configured_output_limit(selection)
    keys = _native_limit_keys(provider)
    if not keys:
        return selection.extra_params
    params = {
        key: value for key, value in selection.extra_params.items() if key not in keys
    }
    if limit is not None:
        params["max_tokens"] = limit
    return params


def _with_output_limit(
    selection: ModelSelection, limit: int, *, summary: bool
) -> ModelSelection:
    limit = _positive_limit("Generation limit", limit)
    provider = selection.provider.provider.lower()
    params = deepcopy(selection.extra_params)
    thinking = selection.thinking
    if summary:
        # Never inherit JSON mode, schema overrides, tool choices or streaming from chat.
        for container in (
            params,
            params.get("extra_body"),
            params.get("generationConfig"),
            params.get("generation_config"),
            params.get("model_kwargs"),
        ):
            if isinstance(container, dict):
                for key in (
                    "response_format",
                    "response_schema",
                    "responseSchema",
                    "response_mime_type",
                    "responseMimeType",
                    "response_json_schema",
                    "responseJsonSchema",
                    "tools",
                    "tool_choice",
                    "functions",
                    "function_call",
                    "stream",
                    "streaming",
                ):
                    container.pop(key, None)
                for key in ("text", "output_config"):
                    if isinstance(container.get(key), dict):
                        container[key].pop("format", None)
                        if not container[key]:
                            container.pop(key)
    if provider == "google":
        fields = (
            (*_GOOGLE_LIMITS, "candidate_count", "candidateCount")
            if summary
            else _GOOGLE_LIMITS
        )
        for key in fields:
            params.pop(key, None)
            for container in ("generationConfig", "generation_config"):
                nested = params.get(container)
                if isinstance(nested, dict):
                    nested.pop(key, None)
        params["max_output_tokens"] = limit
    elif keys := _native_limit_keys(provider):
        if summary:
            params.pop("n", None)
        for key in keys:
            params.pop(key, None)
        thinking_budget = _anthropic_thinking_budget(selection)
        if thinking_budget is not None:
            if limit <= thinking_budget:
                raise OutputLimitError(
                    "Summary generation limit must exceed the Anthropic thinking budget."
                )
            assert thinking is not None
            thinking = thinking.model_copy(update={"max_tokens": limit})
        else:
            params["max_tokens"] = limit
    else:
        raise OutputLimitError(
            "The summary provider does not have a supported generation-limit adapter."
        )
    return selection.model_copy(update={"extra_params": params, "thinking": thinking})


def main_output_selection(
    selection: ModelSelection, limit: int | None, connection: ModelConnection
) -> ModelSelection:
    prepared = (
        selection.model_copy(deep=True)
        if limit is None or configured_output_limit(selection) is not None
        else _with_output_limit(selection, limit, summary=False)
    )
    prepared._prepared_connection = connection
    return prepared


def summary_output_selection(selection: ModelSelection, limit: int) -> ModelSelection:
    """Apply the ceiling to the same native fields used in chat requests."""
    return _with_output_limit(selection, limit, summary=True)


def summary_thinking_reserve(selection: ModelSelection) -> int:
    thinking = selection.thinking
    if thinking and thinking.type == "budget" and isinstance(thinking.value, int):
        # A negative Google budget asks the model to choose dynamically.
        return max(0, thinking.value)
    return 0


def _anthropic_thinking_budget(selection: ModelSelection) -> int | None:
    thinking = selection.thinking
    if (
        selection.provider.provider.lower() == "anthropic"
        and thinking is not None
        and thinking.type == "budget"
        and isinstance(thinking.value, int)
    ):
        return thinking.value
    return None
