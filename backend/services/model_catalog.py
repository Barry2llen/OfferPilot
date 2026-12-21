import asyncio
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

import httpx

from schemas.model_catalog import CatalogProvider, ModelCatalogResponse
from schemas.model_provider import CatalogProviderId, ModelConnection
from services.catalog_snapshot import BUNDLED, PRESETS, SOURCE, CatalogSnapshot
from utils.logger import logger

type Origin = Literal["bundled", "cache", "previous", "unavailable"]
_CHECK_INTERVAL = timedelta(days=1)
_RETRY_SECONDS = 3600
_MAX_DOWNLOAD = 32 * 1024 * 1024


class CatalogRefreshError(Exception):
    """An update failed before a new snapshot could be activated."""


def builtin_provider_id(
    protocol: str, connection: ModelConnection
) -> CatalogProviderId | None:
    """Identify the resolved route independently of the user's search catalog."""
    api = connection.official_api
    if api is not None:
        return "google" if api == "gemini" else api
    if protocol != "OpenAI Compatible" or not connection.base_url:
        return None
    try:
        parts = urlsplit(connection.base_url)
    except ValueError:
        return None
    if parts.scheme != "https" or parts.query or parts.fragment:
        return None
    origin = parts.netloc.lower().removesuffix(":443")
    endpoint = f"https://{origin}{parts.path.rstrip('/')}"
    return next(
        (
            key
            for key, (kind, url) in PRESETS.items()
            if kind == protocol and url == endpoint
        ),
        None,
    )


@lru_cache(maxsize=1)
def _read_bundle() -> CatalogSnapshot:
    return CatalogSnapshot.read(BUNDLED)


def bundled_snapshot() -> CatalogSnapshot | None:
    """Local fallback for agents running without an application catalog."""
    try:
        return _read_bundle()
    except (OSError, ValueError):
        return None


async def fetch_catalog(current: CatalogSnapshot | None) -> CatalogSnapshot:
    headers = {"Accept": "application/json", "Accept-Encoding": "identity"}
    if current and current.etag:
        headers["If-None-Match"] = current.etag
    async with asyncio.timeout(60), httpx.AsyncClient(timeout=20) as client:
        async with client.stream("GET", SOURCE, headers=headers) as response:
            if response.status_code == 304 and current and current.etag:
                return current.model_copy(update={"checked_at": datetime.now(UTC)})
            response.raise_for_status()
            result = bytearray()
            async for part in response.aiter_bytes(chunk_size=65536):
                if len(result) + len(part) > _MAX_DOWNLOAD:
                    raise ValueError("Catalog exceeds size limit")
                result.extend(part)
            etag = response.headers.get("etag")
    return await asyncio.to_thread(
        CatalogSnapshot.from_upstream, bytes(result), etag=etag
    )


class ModelCatalogService:
    """One local view and one in-flight update shared by all callers in the app."""

    def __init__(self, directory: Path, *, auto_update: bool) -> None:
        self.auto_update = auto_update
        self._current = directory / "current.json"
        self._previous = directory / "previous.json"
        self._update: asyncio.Task[None] | None = None
        self._scheduler: asyncio.Task[None] | None = None
        self._snapshot: CatalogSnapshot | None = None
        self._origin: Origin = "unavailable"

    def _load(self) -> None:
        sources: list[tuple[Path, Origin]] = [
            (self._current, "cache"),
            (self._previous, "previous"),
            (BUNDLED, "bundled"),
        ]
        for path, origin in sources:
            try:
                self._snapshot = (
                    _read_bundle() if path == BUNDLED else CatalogSnapshot.read(path)
                )
                if self._snapshot.schema_version == 1 and path != BUNDLED:
                    try:
                        self._snapshot = self._snapshot.upgrade_dates(_read_bundle())
                    except (OSError, ValueError):
                        # An older cache is still usable when the bundle is damaged.
                        self._snapshot.etag = None
                self._origin = origin
                return
            except FileNotFoundError:
                continue
            except (OSError, ValueError) as error:
                logger.warning(
                    "Ignoring unreadable catalog {} ({})", path, type(error).__name__
                )

    async def start(self) -> None:
        await asyncio.to_thread(self._load)
        if self.auto_update:
            self._scheduler = asyncio.create_task(self._run())

    async def shutdown(self) -> None:
        tasks = [task for task in (self._scheduler, self._update) if task is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _run(self) -> None:
        while True:
            if self._snapshot:
                age = datetime.now(UTC) - self._snapshot.checked_at
                delay = (_CHECK_INTERVAL - age).total_seconds()
                if delay > 0:
                    await asyncio.sleep(min(delay, _CHECK_INTERVAL.total_seconds()))
                    continue
            try:
                await self.refresh()
            except CatalogRefreshError:
                await asyncio.sleep(_RETRY_SECONDS)

    def _save(self, candidate: CatalogSnapshot) -> None:
        # Never rotate a damaged current file over a working fallback.
        if (
            self._origin == "cache"
            and self._snapshot
            and self._snapshot.version != candidate.version
        ):
            self._snapshot.write(self._previous)
        candidate.write(self._current)

    async def _refresh(self) -> None:
        try:
            candidate = await fetch_catalog(self._snapshot)
            await asyncio.to_thread(self._save, candidate)
        except (
            httpx.HTTPError,
            httpx.InvalidURL,
            ImportError,  # HTTPX can fail to initialize an optional SOCKS transport.
            OSError,
            ValueError,
            RecursionError,
        ) as error:
            logger.warning("Catalog refresh failed ({})", type(error).__name__)
            raise CatalogRefreshError from error
        self._snapshot = candidate
        self._origin = "cache"

    async def refresh(self) -> None:
        if self._update is None or self._update.done():
            self._update = asyncio.create_task(self._refresh())
        await asyncio.shield(self._update)

    def current_snapshot(self) -> CatalogSnapshot | None:
        """Read the active snapshot without I/O or triggering an update."""
        return self._snapshot

    def view(
        self, provider_id: CatalogProviderId | None = None
    ) -> ModelCatalogResponse:
        snapshot = self._snapshot
        return ModelCatalogResponse(
            source=SOURCE,
            version=snapshot.version if snapshot else None,
            fetched_at=snapshot.fetched_at if snapshot else None,
            checked_at=snapshot.checked_at if snapshot else None,
            origin=self._origin,
            auto_update=self.auto_update,
            providers=[
                CatalogProvider(
                    id=key,
                    provider=provider,
                    base_url=url,
                    models=snapshot.models[key] if snapshot else [],
                )
                for key, (provider, url) in PRESETS.items()
                if provider_id is None or provider_id == key
            ],
        )


__all__ = [
    "CatalogRefreshError",
    "ModelCatalogService",
    "builtin_provider_id",
    "bundled_snapshot",
    "fetch_catalog",
]
