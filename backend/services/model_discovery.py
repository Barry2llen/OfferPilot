"""Bounded model discovery on the saved provider route. Never issue a generation."""

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlencode, urlsplit

import httpx

from schemas.model_metadata import DiscoveredModel, DiscoveryResponse
from schemas.model_provider import ModelConnection, ModelProvider
from schemas.model_selection import ModelSelection
from utils.model_connection import OPENAI_PROVIDERS, resolve_provider_connection

_MAX_MODELS = 5000
_MAX_PAGES = 32
_MAX_BYTES = 8 * 1024 * 1024
_LOOKUP_ERRORS = (
    httpx.HTTPError,
    httpx.InvalidURL,
    ImportError,
    TimeoutError,
    ValueError,
    OSError,
    RecursionError,
)


def anthropic_beta(selection: ModelSelection) -> str | None:
    betas = selection.extra_params.get("betas")
    if isinstance(betas, list) and betas and all(isinstance(b, str) for b in betas):
        return ",".join(betas)
    return None


@dataclass(frozen=True, slots=True)
class DiscoveryEndpoint:
    url: str
    headers: dict[str, str] = field(repr=False)
    kind: str

    @classmethod
    def for_route(
        cls,
        provider: ModelProvider,
        connection: ModelConnection,
        beta: str | None = None,
    ) -> "DiscoveryEndpoint | None":
        base = (connection.base_url or "").rstrip("/")
        if connection.vertexai or not base:
            return None
        try:
            parts = urlsplit(base)
            if (
                parts.scheme not in {"http", "https"}
                or not parts.hostname
                or parts.username
                or parts.query
                or parts.fragment
            ):
                return None
        except ValueError:
            return None
        # An unset address may resolve to a gateway via the environment. Check
        # the original destination before credentials enter any request headers.
        saved_base = provider.base_url
        if not saved_base:
            saved = resolve_provider_connection(provider)
            if not saved.official_api or saved.official_api != connection.official_api:
                return None
            saved_base = saved.base_url
        if not saved_base or base != saved_base.rstrip("/"):
            return None
        key = connection.api_key if connection.official_api else provider.api_key
        kind = provider.provider.lower()
        headers: dict[str, str] = {}
        if kind == "google":
            if key:
                headers["x-goog-api-key"] = key
            version = connection.api_version or "v1beta"
            if not base.endswith(f"/{version}"):
                base += f"/{version}"
        elif kind == "anthropic":
            if not base.endswith("/v1"):
                base += "/v1"
            headers["anthropic-version"] = connection.api_version or "2023-06-01"
            if key:
                headers["authorization"] = f"Bearer {key}"
            if beta:
                headers["anthropic-beta"] = beta
        elif kind in OPENAI_PROVIDERS or kind == "deepseek":
            if key:
                headers["authorization"] = f"Bearer {key}"
            if connection.official_api == "openai":
                if connection.organization:
                    headers["OpenAI-Organization"] = connection.organization
                if connection.project:
                    headers["OpenAI-Project"] = connection.project
        else:
            return None
        return cls(f"{base}/models", headers, kind)

    def _id(self, record: dict[str, Any]) -> str | None:
        if self.kind == "google":
            methods = record.get("supportedGenerationMethods")
            if isinstance(methods, list) and "generateContent" not in methods:
                return None
            name = record.get("name")
            if isinstance(name, str):
                return name.removeprefix("models/")
        return record.get("id")

    def _next_query(self, page: dict[str, Any]) -> str:
        # Treat cursors as opaque tokens. Never follow arbitrary provider URLs.
        if self.kind == "google":
            token = page.get("nextPageToken")
            if token is None or token == "":
                return ""
            if isinstance(token, str):
                return urlencode({"pageToken": token})
        elif page.get("has_more") is True:
            last = page.get("last_id")
            if isinstance(last, str) and last:
                return urlencode({"after_id": last})
        else:
            return ""
        raise ValueError("Invalid model cursor")

    async def _read_json(
        self, client: httpx.AsyncClient, url: str, remaining: int
    ) -> tuple[object, int]:
        async with client.stream("GET", url, headers=self.headers) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.aiter_bytes():
                remaining -= len(chunk)
                if remaining < 0:
                    raise ValueError("Model metadata response too large")
                data.extend(chunk)
        return json.loads(data), remaining

    async def _pages(
        self,
        client: httpx.AsyncClient,
        entries: dict[str, dict[str, Any]],
        target: str | None,
    ) -> None:
        query = ""
        seen: set[str] = set()
        remaining = _MAX_BYTES
        for _ in range(_MAX_PAGES):
            if query in seen or len(query) > 8192:
                raise ValueError("Invalid model pagination")
            seen.add(query)
            url = self.url + (f"?{query}" if query else "")
            page, remaining = await self._read_json(client, url, remaining)
            key = "models" if self.kind == "google" else "data"
            if not isinstance(page, dict) or not isinstance(page.get(key), list):
                raise ValueError("Invalid model list")
            for raw in page[key]:
                if not isinstance(raw, dict):
                    continue
                name = self._id(raw)
                if not isinstance(name, str) or not name.strip() or len(name) > 255:
                    continue
                if not _valid_text(name):
                    continue
                if len(entries) >= _MAX_MODELS:
                    raise ValueError("Model count limit reached")
                entries.setdefault(name, raw)
                if name == target:
                    return
            query = self._next_query(page)
            if not query:
                return
        raise ValueError("Too many model pages")

    async def list_models(self) -> tuple[DiscoveryResponse, dict[str, dict[str, Any]]]:
        entries: dict[str, dict[str, Any]] = {}
        result = DiscoveryResponse(models=[], status="complete")
        try:
            async with asyncio.timeout(8), httpx.AsyncClient(timeout=5) as client:
                await self._pages(client, entries, None)
        except _LOOKUP_ERRORS:
            result.status = "partial" if entries else "unavailable"
        for model_id, raw in entries.items():
            label = raw.get("display_name") or raw.get("displayName") or raw.get("name")
            result.models.append(
                DiscoveredModel(
                    id=model_id,
                    name=label
                    if isinstance(label, str)
                    and _valid_text(label)
                    and len(label) <= 255
                    and label != model_id
                    else None,
                )
            )
        return result, entries

    async def lookup(self, model_id: str, timeout: float) -> dict[str, Any] | None:
        try:
            async with (
                asyncio.timeout(timeout),
                httpx.AsyncClient(timeout=timeout) as client,
            ):
                if self.kind in {"google", "anthropic"}:
                    target = (
                        model_id.removeprefix("models/")
                        if self.kind == "google"
                        else model_id
                    )
                    if not target or target in {".", ".."}:
                        return None
                    url = f"{self.url}/{quote(target, safe='')}"
                    raw, _ = await self._read_json(client, url, _MAX_BYTES)
                    if not isinstance(raw, dict):
                        return None
                    # A provider may omit the ID on a single-model lookup. An
                    # explicit different ID must not populate this selection.
                    if self._id(raw) not in (None, target):
                        return None
                    if self.kind == "google":
                        methods = raw.get("supportedGenerationMethods")
                        if (
                            isinstance(methods, list)
                            and "generateContent" not in methods
                        ):
                            return None
                    return raw
                entries: dict[str, dict[str, Any]] = {}
                await self._pages(client, entries, model_id)
                return entries.get(model_id)
        except _LOOKUP_ERRORS:
            return None


def _valid_text(text: str) -> bool:
    # Do not pass invalid Unicode (including JSON surrogate escapes) to the API.
    return text.isprintable()


__all__ = ["DiscoveryEndpoint", "anthropic_beta"]
