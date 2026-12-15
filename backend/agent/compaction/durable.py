"""Checkpoint projection of accepted memory. Request configuration never enters it."""

from collections.abc import Mapping, Sequence
from typing import Any

from langchain_core.messages import BaseMessage

from ..base import ContextCompactionSnapshot, ContextCompactionStatus
from .errors import ContextCompactionError
from .memory import TaskMemory
from .models import CompactionContext
from .sources import SourceRegistry, encode, fingerprint
from .summary_input import SUMMARY_ENVELOPE


def normalized_revision(value: object) -> int:
    """Invalid checkpoint generations restart at zero after raw-history recovery."""
    return value if type(value) is int and value >= 0 else 0


def _evidence(registry: SourceRegistry, count: int, refs: set[str]) -> dict[str, int]:
    # A retrieval page may refer to an earlier record. Map to the original source.
    return {
        ref: registry.origins[ref]
        for ref in refs
        if registry.origins.get(ref, count) < count
    }


def _memory_digest(snapshot: Mapping[str, Any]) -> str:
    return fingerprint(
        encode(
            [
                snapshot.get("revision"),
                snapshot.get("history_digest"),
                snapshot.get("retained_indexes"),
                snapshot.get("auto_compacted"),
                [m.content for m in snapshot["messages"]],
            ]
        )
    )


def valid_empty_memory(snapshot: Mapping[str, Any], thread: str) -> bool:
    """Recognize an explicit invalidation or pending marker during child recovery."""
    revision = snapshot.get("revision")
    return (
        type(revision) is int
        and revision >= 0
        and snapshot.get("status") in ("complete", "pending_auto_compact")
        and type(snapshot.get("source_message_count")) is int
        and snapshot.get("source_message_count") == 0
        and snapshot.get("messages") == []
        and snapshot.get("source_message_ids") == []
        and snapshot.get("retained_indexes") == []
        and snapshot.get("auto_compacted") is False
        and snapshot.get("evidence") == {}
        and snapshot.get("versions") == {}
        and snapshot.get("history_digest") == fingerprint(thread)
        and snapshot.get("memory_digest") == _memory_digest(snapshot)
    )


def valid_memory(snapshot: ContextCompactionSnapshot, registry: SourceRegistry) -> bool:
    return _matches_snapshot(snapshot, registry) and registry.references_available(
        set(snapshot.get("evidence", {}))
    )


def _matches_snapshot(
    snapshot: ContextCompactionSnapshot, registry: SourceRegistry
) -> bool:
    count = snapshot["source_message_count"]
    retained = snapshot.get("retained_indexes")
    revision = snapshot.get("revision")
    if (
        type(revision) is not int
        or revision < 0
        or not isinstance(retained, list)
        or any(type(i) is not int or not 0 <= i < count for i in retained)
        or sorted(set(retained)) != retained
        or snapshot.get("memory_digest") != _memory_digest(snapshot)
    ):
        return False
    messages = snapshot["messages"]
    if not messages:
        return valid_empty_memory(snapshot, registry.thread)
    if len(messages) != 1 or not str(messages[0].content).startswith(SUMMARY_ENVELOPE):
        return False
    message = messages[0]
    refs = message.additional_kwargs.get("_task_memory_refs")
    if refs is None:
        return revision == 0
    if not isinstance(refs, list) or not all(isinstance(r, str) for r in refs):
        return False
    try:
        memory = TaskMemory.model_validate_json(
            str(message.content).removeprefix(SUMMARY_ENVELOPE)
        )
    except ValueError:
        return False
    expected = memory.references()
    return (
        set(refs) == expected
        and expected <= registry.sources.keys()
        and snapshot.get("versions") == {r: registry.sources[r].version for r in refs}
        and snapshot.get("evidence") == _evidence(registry, count, expected)
        and set(snapshot.get("evidence", {})) == expected
    )


def durable_snapshot(
    context: CompactionContext,
    raw: Sequence[BaseMessage],
    status: ContextCompactionStatus,
    accepted: bool,
) -> ContextCompactionSnapshot:
    registry = context.registry
    assert registry is not None
    previous = context.snapshot
    if previous and "revision" in previous and not accepted:
        return {**previous, "status": status}
    summary = next((e for e in context.entries if e.kind == "summary"), None)
    covered = {s.index for s in summary.sources} if summary else set()
    count = max(covered, default=-1) + 1
    refs = (
        set(summary.rendered.additional_kwargs.get("_task_memory_refs", []))
        if summary
        else set()
    )
    # Invalidation drops coverage, never the generation counter.
    revision = context.base_revision + int(accepted)
    snapshot: ContextCompactionSnapshot = {
        "messages": [summary.rendered] if summary else [],
        "source_message_count": count,
        "source_message_ids": [m.id for m in raw[:count]],
        "retained_indexes": [i for i in range(count) if i not in covered],
        "history_digest": registry.prefixes[count],
        "evidence": _evidence(registry, count, refs),
        "versions": {
            r: registry.sources[r].version for r in refs if r in registry.sources
        },
        "status": status,
        "auto_compacted": accepted
        or bool(summary and previous and previous["auto_compacted"]),
        "revision": revision,
    }
    snapshot["memory_digest"] = _memory_digest(snapshot)
    # Candidate evidence was checked after generation. ModelCallGraph rechecks
    # the live deletion set after the final budget and protocol checks.
    if not _matches_snapshot(snapshot, registry):
        raise ContextCompactionError("Invalid memory coverage or evidence.")
    return snapshot


__all__ = [
    "durable_snapshot",
    "normalized_revision",
    "valid_empty_memory",
    "valid_memory",
]
