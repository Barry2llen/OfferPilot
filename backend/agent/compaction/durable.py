"""A handoff covers one contiguous raw prefix. Older formats rebuild from raw."""

from collections.abc import Mapping, Sequence
from typing import Any, cast

from langchain_core.messages import BaseMessage

from ..base import ContextCompactionSnapshot, ContextCompactionStatus
from .models import CompactionContext
from .sources import SourceRegistry, encode, fingerprint
from .summary_input import is_input
from .summary_xml import parse_summary

FORMAT_VERSION = 4


def normalized_revision(value: object) -> int:
    return value if type(value) is int and value >= 0 else 0


def _prefix(
    raw: Sequence[BaseMessage], registry: SourceRegistry | None, thread: str, count: int
) -> str:
    if registry:
        return registry.prefixes[count]
    digest = fingerprint(thread)
    for message in raw[:count]:
        digest = fingerprint(encode([digest, message.model_dump(mode="json")]))
    return digest


def _memory_digest(snapshot: Mapping[str, Any]) -> str:
    if snapshot.get("format_version") != FORMAT_VERSION:
        # Only empty v2 invalidation markers are adopted during interrupted recovery.
        return fingerprint(
            encode(
                [
                    snapshot.get("revision"),
                    snapshot.get("history_digest"),
                    snapshot.get("retained_indexes"),
                    snapshot.get("auto_compacted"),
                    [],
                ]
            )
        )
    return fingerprint(
        encode(
            [
                FORMAT_VERSION,
                snapshot.get("revision"),
                snapshot.get("history_digest"),
                snapshot.get("source_message_count"),
                snapshot.get("deleted_indexes"),
                snapshot.get("summary"),
                snapshot.get("user_input_count"),
            ]
        )
    )


def valid_empty_memory(snapshot: Mapping[str, Any], thread: str) -> bool:
    revision = snapshot.get("revision")
    return (
        type(revision) is int
        and revision >= 0
        and snapshot.get("status") in ("complete", "pending_auto_compact")
        and type(snapshot.get("source_message_count")) is int
        and snapshot.get("source_message_count") == 0
        and snapshot.get("source_message_ids") == []
        and snapshot.get("auto_compacted") is False
        and snapshot.get("history_digest") == fingerprint(thread)
        and (
            (
                snapshot.get("format_version") == FORMAT_VERSION
                and snapshot.get("summary") == ""
                and snapshot.get("user_input_count") == 0
                and snapshot.get("deleted_indexes") == []
            )
            or (
                "format_version" not in snapshot
                and snapshot.get("messages") == []
                and snapshot.get("retained_indexes") == []
                and snapshot.get("evidence") == {}
                and snapshot.get("versions") == {}
            )
        )
        and snapshot.get("memory_digest") == _memory_digest(snapshot)
    )


def read_snapshot(
    state: Mapping[str, Any],
    messages: Sequence[BaseMessage],
    registry: SourceRegistry | None = None,
    thread: str = "",
) -> ContextCompactionSnapshot | None:
    snapshot = state.get("context_compaction")
    # Rebuild v1/v2/v3, including all retained holes, from the authoritative history.
    # Never alternate between the old rendered tail and the new projection.
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("format_version") != FORMAT_VERSION
    ):
        return None
    count = snapshot.get("source_message_count")
    revision = snapshot.get("revision")
    text = snapshot.get("summary")
    if (
        type(count) is not int
        or not 0 <= count <= len(messages)
        or type(revision) is not int
        or revision < 0
        or not isinstance(text, str)
        or bool(text.strip()) != bool(count)
        or type(snapshot.get("user_input_count")) is not int
        or snapshot.get("user_input_count") != sum(map(is_input, messages[:count]))
        or (count and parse_summary(text, snapshot["user_input_count"]) is None)
        or (count and not revision)
        or snapshot.get("auto_compacted") is not bool(count)
        or snapshot.get("status") not in ("complete", "pending_auto_compact")
        or snapshot.get("source_message_ids") != [m.id for m in messages[:count]]
        or snapshot.get("history_digest") != _prefix(messages, registry, thread, count)
        or snapshot.get("deleted_indexes") != _deleted(registry, count)
        or snapshot.get("memory_digest") != _memory_digest(snapshot)
    ):
        return None
    return cast(ContextCompactionSnapshot, snapshot)


def _deleted(registry: SourceRegistry | None, count: int) -> list[int]:
    return sorted(i for i in (registry.deleted or ()) if i < count) if registry else []


def durable_snapshot(
    context: CompactionContext,
    raw: Sequence[BaseMessage],
    status: ContextCompactionStatus,
) -> ContextCompactionSnapshot:
    accepted = context.summary is not None
    if not accepted and context.snapshot is not None:
        return {**context.snapshot, "status": status}
    count = context.coverage_end if accepted else 0
    snapshot: ContextCompactionSnapshot = {
        "format_version": FORMAT_VERSION,
        "user_input_count": sum(map(is_input, raw[:count])),
        "summary": context.summary or "",
        "source_message_count": count,
        "source_message_ids": [m.id for m in raw[:count]],
        "history_digest": _prefix(
            raw, context.registry, context.request.thread_id, count
        ),
        "deleted_indexes": _deleted(context.registry, count),
        "status": status,
        "auto_compacted": accepted,
        "revision": context.base_revision + int(accepted),
    }
    snapshot["memory_digest"] = _memory_digest(snapshot)
    return snapshot


__all__ = [
    "FORMAT_VERSION",
    "durable_snapshot",
    "normalized_revision",
    "valid_empty_memory",
    "read_snapshot",
]
