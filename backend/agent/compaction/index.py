"""Bounded process-local evidence indexes, owned by one Supervisor/database."""

from collections import OrderedDict
from collections.abc import Sequence
from dataclasses import dataclass
from threading import Lock
from time import perf_counter

from langchain_core.messages import BaseMessage

from db.engine import DatabaseManager
from utils.logger import logger

from .sources import SourceRegistry


@dataclass(slots=True)
class IndexStats:
    full: int = 0
    incremental: int = 0
    hits: int = 0
    messages: int = 0
    payload_bytes: int = 0
    elapsed_ms: float = 0


class RegistryCache:
    def __init__(
        self,
        database: DatabaseManager,
        *,
        capacity: int = 32,
        max_bytes: int = 64 << 20,
    ) -> None:
        self.database = database
        self.capacity = capacity
        self.max_bytes = max_bytes
        self.stats = IndexStats()
        self._entries: OrderedDict[str, SourceRegistry] = OrderedDict()
        self._lock = Lock()

    def build(self, thread: str, messages: Sequence[BaseMessage]) -> SourceRegistry:
        start = perf_counter()
        with self._lock:
            old = self._entries.get(thread)
        result = old.appended(messages) if old else None
        base = old if result else None
        if result is None:
            result = SourceRegistry(self.database, thread, messages)
        count = len(messages) - (len(base.keys) if base else 0)
        size = result.indexed_bytes - (base.indexed_bytes if base else 0)
        elapsed = (perf_counter() - start) * 1000
        with self._lock:
            if self._entries.get(thread) is old:
                self._entries.pop(thread, None)
                if result.indexed_bytes <= self.max_bytes:
                    self._entries[thread] = result
                while self._entries and (
                    len(self._entries) > self.capacity
                    or sum(r.indexed_bytes for r in self._entries.values())
                    > self.max_bytes
                ):
                    self._entries.popitem(last=False)
            stats = self.stats
            stats.full += int(base is None)
            stats.incremental += int(base is not None and count > 0)
            stats.hits += int(base is result)
            stats.messages += count
            stats.payload_bytes += size
            stats.elapsed_ms += elapsed
            logger.debug(
                "Source index full={} incremental={} hits={} validated_prefix={} indexed={} bytes={} elapsed_ms={:.2f}",
                stats.full,
                stats.incremental,
                stats.hits,
                len(messages) - count,
                count,
                size,
                elapsed,
            )
        return result


__all__ = ["RegistryCache", "IndexStats"]
