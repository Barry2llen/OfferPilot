"""Normalize only fields explicitly documented or supplied by the current route."""

from dataclasses import dataclass
from math import isfinite
from typing import Any

from schemas.model_capacity import CapacityLimits
from schemas.model_catalog import CatalogModel
from schemas.model_metadata import ModelFeatures, Price


def _tokens(*values: object) -> int | None:
    return next((v for v in values if type(v) is int and 0 < v <= 2_147_483_647), None)


def _object(raw: object) -> dict[str, Any]:
    return raw if isinstance(raw, dict) else {}


def _flag(*values: object) -> bool | None:
    for value in values:
        if isinstance(value, dict):
            value = value.get("supported")
        if isinstance(value, bool):
            return value
    return None


def _modalities(values: object) -> set[str] | None:
    if (
        isinstance(values, list)
        and values
        and all(isinstance(v, str) and v for v in values)
    ):
        return set(values)
    return None


def _provider_prices(raw: dict[str, Any]) -> dict[str, Price]:
    # OpenRouter quotes rates per token, not per million tokens. A router's
    # variable rate must also block a misleading fixed catalog fallback.
    prices = {}
    pricing = _object(raw.get("pricing"))
    for key, operation, unit in (
        ("prompt", "input", "token"),
        ("completion", "output", "token"),
        ("input_cache_read", "cache_read", "token"),
        ("input_cache_write", "cache_write", "token"),
        ("internal_reasoning", "reasoning", "token"),
        ("request", "request", "request"),
        ("image", "image", "image"),
        ("web_search", "web_search", "search"),
    ):
        amount = pricing.get(key)
        if isinstance(amount, bool) or not isinstance(amount, (str, int, float)):
            continue
        try:
            value = float(amount)
        except (ValueError, OverflowError):
            continue
        if isfinite(value) and value >= 0:
            prices[operation] = Price(value=value, unit=f"USD/{unit}")
        elif value == -1 and key in {"prompt", "completion"}:
            prices[operation] = Price(value=None, unit=f"USD/{unit}")
    return prices


@dataclass(frozen=True, slots=True)
class ModelFacts:
    limits: CapacityLimits
    features: ModelFeatures

    def fields(self) -> dict[str, Any]:
        """Flatten independent observations for merging, aging and provenance."""
        return {
            **self.limits.model_dump(exclude_none=True),
            **self.features.model_dump(exclude_none=True, exclude={"prices"}),
            **{f"prices.{k}": v for k, v in self.features.prices.items()},
        }

    @classmethod
    def from_fields(cls, fields: dict[str, Any]) -> "ModelFacts":
        prices = {
            k.removeprefix("prices."): v
            for k, v in fields.items()
            if k.startswith("prices.")
        }
        return cls(
            CapacityLimits.model_validate(fields),
            ModelFeatures.model_validate({**fields, "prices": prices}),
        )

    @classmethod
    def from_catalog(cls, model: CatalogModel, unit: str) -> "ModelFacts":
        inputs = _modalities(model.input_modalities)
        prices = model.cost.model_dump(exclude_none=True) if model.cost else {}
        return cls(
            CapacityLimits(
                context_window_tokens=_tokens(model.context),
                max_input_tokens=_tokens(model.input_limit),
                max_output_tokens=_tokens(model.output_limit),
            ),
            ModelFeatures(
                image_input="image" in inputs if inputs is not None else None,
                audio_input="audio" in inputs if inputs is not None else None,
                video_input="video" in inputs if inputs is not None else None,
                reasoning=model.reasoning,
                tool_call=model.tool_call,
                prices={
                    k: Price(value=v, unit=unit)
                    for k, v in prices.items()
                    if v is not None
                },
            ),
        )

    @classmethod
    def from_provider(cls, raw: dict[str, Any], protocol: str) -> "ModelFacts":
        generic = cls._provider_record(raw, protocol)
        specific = _object(_object(raw.get("api_capabilities")).get(protocol))
        if not specific:
            return generic
        # A protocol may use different aliases and publish only some prices or
        # capabilities. Merge normalized facts, including explicit false and zero.
        scoped = cls._provider_record(specific, protocol)
        return cls.from_fields(generic.fields() | scoped.fields())

    @classmethod
    def _provider_record(cls, record: dict[str, Any], protocol: str) -> "ModelFacts":
        caps = _object(record.get("capabilities"))
        inputs = (
            _modalities(record.get("input_modalities"))
            or _modalities(_object(record.get("architecture")).get("input_modalities"))
            or _modalities(_object(record.get("modalities")).get("input"))
        )
        parameters = _modalities(record.get("supported_parameters"))

        def modality(name: str) -> bool | None:
            key = f"{name}_input"
            return _flag(
                record.get(key),
                record.get(f"supports_{key}"),
                caps.get(key),
                name in inputs if inputs is not None else None,
            )

        limits = _object(record.get("limit"))
        window = _tokens(
            record.get("context_window"),
            record.get("context_window_tokens"),
            record.get("context_length"),
            record.get("max_context_tokens"),
            limits.get("context"),
        )
        input_limit = _tokens(
            record.get("max_input_tokens"),
            record.get("input_limit"),
            limits.get("input"),
        )
        output_limit = _tokens(
            record.get("max_output_tokens"),
            record.get("output_limit"),
            limits.get("output"),
            _object(record.get("top_provider")).get("max_completion_tokens"),
        )
        if protocol == "anthropic":
            window = window or input_limit
            input_limit = None
            output_limit = output_limit or _tokens(record.get("max_tokens"))
        elif protocol == "google":
            input_limit = _tokens(record.get("inputTokenLimit")) or input_limit
            output_limit = _tokens(record.get("outputTokenLimit")) or output_limit
        return cls(
            CapacityLimits(
                context_window_tokens=window,
                max_input_tokens=input_limit,
                max_output_tokens=output_limit,
            ),
            ModelFeatures(
                image_input=modality("image"),
                audio_input=modality("audio"),
                video_input=modality("video"),
                reasoning=_flag(
                    record.get("reasoning"),
                    record.get("thinking"),
                    caps.get("thinking"),
                    caps.get("reasoning"),
                    record.get("supports_reasoning"),
                    True
                    if _modalities(
                        _object(record.get("effort")).get("supported_levels")
                    )
                    else None,
                    True if parameters and "reasoning" in parameters else None,
                ),
                tool_call=_flag(
                    record.get("tool_call"),
                    caps.get("tool_call"),
                    record.get("supports_tool_calling"),
                    True if parameters and "tools" in parameters else None,
                ),
                prices=_provider_prices(record),
            ),
        )


__all__ = ["ModelFacts"]
