"""Offline Models.dev v1 data, separate from the connections used for requests."""

import hashlib
import json
import os
from datetime import UTC, datetime
from functools import cached_property
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Literal, Self

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from schemas.model_catalog import CatalogModel
from schemas.model_provider import CatalogProviderId, Provider

SOURCE = "https://models.dev/api.json"
BUNDLED = Path(__file__).resolve().parents[1] / "model_catalog" / "models.dev.json"
# A catalog update must never decide where user credentials go.
PRESETS: dict[CatalogProviderId, tuple[Provider, str]] = {
    "openai": ("OpenAI", "https://api.openai.com/v1"),
    "anthropic": ("Anthropic", "https://api.anthropic.com"),
    "google": ("Google", "https://generativelanguage.googleapis.com"),
    "deepseek": ("DeepSeek", "https://api.deepseek.com/v1"),
    "alibaba-cn": (
        "OpenAI Compatible",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
    ),
    "alibaba": (
        "OpenAI Compatible",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    ),
    "moonshotai-cn": ("OpenAI Compatible", "https://api.moonshot.cn/v1"),
    "moonshotai": ("OpenAI Compatible", "https://api.moonshot.ai/v1"),
    "zhipuai": ("OpenAI Compatible", "https://open.bigmodel.cn/api/paas/v4"),
    "zai": ("OpenAI Compatible", "https://api.z.ai/api/paas/v4"),
    "siliconflow-cn": ("OpenAI Compatible", "https://api.siliconflow.cn/v1"),
    "siliconflow": ("OpenAI Compatible", "https://api.siliconflow.com/v1"),
    "openrouter": ("OpenAI Compatible", "https://openrouter.ai/api/v1"),
}

type Models = dict[CatalogProviderId, list[CatalogModel]]


def _object(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("Invalid Models.dev data")
    return value


def _model(key: str, raw: dict) -> CatalogModel:
    if not key.strip() or raw.get("id") != key:
        raise ValueError("Invalid provider model ID")
    modalities = _object(raw["modalities"]) if raw.get("modalities") is not None else {}
    limit = _object(raw["limit"]) if raw.get("limit") is not None else {}
    return CatalogModel.model_validate(
        {
            "id": key,
            "name": raw.get("name") or key,
            "release_date": raw.get("release_date"),
            "input_modalities": modalities.get("input"),
            "output_modalities": modalities.get("output"),
            "context": limit.get("context"),
            "input_limit": limit.get("input"),
            "output_limit": limit.get("output"),
            "tool_call": raw.get("tool_call"),
            "reasoning": raw.get("reasoning"),
            "cost": raw.get("cost"),
            "status": raw.get("status"),
        }
    )


def _version(models: Models) -> str:
    values = {
        provider: [m.model_dump(exclude_none=True) for m in entries]
        for provider, entries in models.items()
    }
    canonical = json.dumps(
        values, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(canonical.encode()).hexdigest()


class CatalogSnapshot(BaseModel):
    schema_version: Literal[1, 2] = 2
    source: Literal["https://models.dev/api.json"] = SOURCE
    price_unit: Literal["USD/1M tokens"] = "USD/1M tokens"
    fetched_at: AwareDatetime
    checked_at: AwareDatetime
    etag: str | None = Field(None, max_length=256, pattern=r"^[ -~]+$")
    version: str
    models: Models

    @cached_property
    def _model_index(self) -> dict[tuple[CatalogProviderId, str], CatalogModel]:
        return {
            (provider, model.id): model
            for provider, entries in self.models.items()
            for model in entries
        }

    def find_model(
        self, provider: CatalogProviderId, model_id: str
    ) -> CatalogModel | None:
        return self._model_index.get((provider, model_id))

    @model_validator(mode="after")
    def validate_content(self) -> Self:
        if self.models.keys() != PRESETS.keys() or not all(self.models.values()):
            raise ValueError("Incomplete catalog")
        if self.version != _version(self.models):
            raise ValueError("Catalog checksum mismatch")
        return self

    def upgrade_dates(self, bundle: Self) -> Self:
        """Keep cached models offline and force a complete download on the next check."""
        models: Models = {}
        for key, entries in self.models.items():
            dates = {model.id: model.release_date for model in bundle.models[key]}
            models[key] = [
                model.model_copy(update={"release_date": dates.get(model.id)})
                for model in entries
            ]
        return self.model_copy(
            update={
                "schema_version": 2,
                "models": models,
                "version": _version(models),
                "etag": None,
            }
        )

    @classmethod
    def from_upstream(cls, data: bytes, *, etag: str | None) -> Self:
        root = _object(json.loads(data))
        models: Models = {}
        for key in PRESETS:
            provider = _object(root.get(key))
            if provider.get("id") != key:
                raise ValueError(f"Missing or invalid catalog provider {key}")
            raw = _object(provider.get("models"))
            models[key] = [_model(i, _object(raw[i])) for i in sorted(raw)]
        now = datetime.now(UTC)
        return cls(
            models=models,
            version=_version(models),
            etag=etag,
            fetched_at=now,
            checked_at=now,
        )

    @classmethod
    def read(cls, path: Path) -> Self:
        limit = 16 * 1024 * 1024
        with path.open("rb") as stream:
            data = stream.read(limit + 1)
        if len(data) > limit:
            raise ValueError("Catalog snapshot exceeds size limit")
        return cls.model_validate_json(data)

    def write(self, path: Path, *, pretty: bool = False) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        stream = NamedTemporaryFile(dir=path.parent, delete=False)
        temporary = Path(stream.name)
        try:
            with stream:
                data = self.model_dump_json(
                    exclude_none=True, indent=2 if pretty else None
                )
                stream.write(data.encode("utf-8") + b"\n")
                stream.flush()
                os.fsync(stream.fileno())
            self.read(temporary)
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


__all__ = ["BUNDLED", "PRESETS", "SOURCE", "CatalogSnapshot"]
