from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any, cast

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from utils.chat_attachment_content import attachment_content
from utils.logger import logger

from ..base import ContextCompactionSnapshot
from .durable import valid_memory
from .errors import ContextCompactionError
from .layers.auto import _with_summary
from .memory import TaskMemory
from .models import (
    CompactedMessage,
    MessageRef,
)
from .protection import has_indispensable_payload
from .sources import SourceRegistry
from .summary_input import SUMMARY_ENVELOPE


def _message_ref(index: int, message: BaseMessage) -> MessageRef:
    return MessageRef(index=index, message_id=_message_id(message))


def _message_id(message: BaseMessage) -> str | None:
    value = getattr(message, "id", None)
    return value if isinstance(value, str) else None


def _identity_entries(
    messages: Sequence[BaseMessage],
    *,
    start_index: int = 0,
) -> tuple[CompactedMessage, ...]:
    return tuple(
        CompactedMessage(
            rendered=message,
            sources=(_message_ref(start_index + index, message),),
            kind="identity",
            layer="identity",
        )
        for index, message in enumerate(messages)
    )


def _is_summary_message(message: BaseMessage) -> bool:
    additional_kwargs = getattr(message, "additional_kwargs", {})
    if isinstance(additional_kwargs, Mapping):
        if additional_kwargs.get("_offerpilot_context_compaction") == "summary":
            return True
    return isinstance(message.content, str) and message.content.startswith(
        "[Historical context summary]"
    )


def read_snapshot(
    state: Mapping[str, Any],
    messages: Sequence[BaseMessage],
    registry: SourceRegistry | None = None,
) -> ContextCompactionSnapshot | None:
    raw_snapshot = state.get("context_compaction")
    if not isinstance(raw_snapshot, Mapping):
        return None

    snapshot_messages = raw_snapshot.get("messages")
    source_count = raw_snapshot.get("source_message_count")
    source_ids = raw_snapshot.get("source_message_ids")
    status = raw_snapshot.get("status")
    auto_compacted = raw_snapshot.get("auto_compacted")
    if (
        not isinstance(snapshot_messages, list)
        or not all(isinstance(message, BaseMessage) for message in snapshot_messages)
        or isinstance(source_count, bool)
        or not isinstance(source_count, int)
        or source_count < 0
        or source_count > len(messages)
        or not isinstance(source_ids, list)
        or len(source_ids) != source_count
        or any(item is not None and not isinstance(item, str) for item in source_ids)
        or status not in {"complete", "pending_auto_compact"}
        or not isinstance(auto_compacted, bool)
    ):
        logger.debug(
            lambda: "Compaction snapshot ignored: persisted sidecar failed validation."
        )
        return None

    digest = raw_snapshot.get("history_digest")
    if digest is not None and (
        registry is None
        or (
            digest != registry.prefixes[source_count]
            and (
                "revision" in raw_snapshot
                or digest != registry.legacy_digest(messages[:source_count])
            )
        )
    ):
        return None

    for index, expected_id in enumerate(source_ids):
        if expected_id is not None and _message_id(messages[index]) != expected_id:
            logger.debug(
                lambda: (
                    "Compaction snapshot ignored: source message identity mismatch "
                    f"at index={index}."
                )
            )
            return None

    snapshot = cast(ContextCompactionSnapshot, raw_snapshot)
    if "revision" in snapshot:
        if registry is None or not digest or not valid_memory(snapshot, registry):
            return None
    return snapshot


def _snapshot_entries(
    snapshot: ContextCompactionSnapshot, raw_messages: Sequence[BaseMessage]
) -> tuple[CompactedMessage, ...] | None:
    count = snapshot["source_message_count"]
    prefix = raw_messages[:count]
    if "revision" in snapshot:
        exceptions = set(snapshot.get("retained_indexes", []))
        retained = tuple(
            CompactedMessage(
                prefix[i], (_message_ref(i, prefix[i]),), "identity", "identity"
            )
            for i in sorted(exceptions)
        )
        if not snapshot["messages"]:
            return retained
        summary = CompactedMessage(
            snapshot["messages"][0],
            tuple(
                _message_ref(i, m) for i, m in enumerate(prefix) if i not in exceptions
            ),
            "summary",
            "durable",
            True,
        )
        return _with_summary(retained, summary)

    # Older snapshots may omit positions. Never use the rendered offset as a raw ID.
    positions = snapshot.get("source_indexes")
    if positions is not None and (
        not isinstance(positions, list) or len(positions) != len(snapshot["messages"])
    ):
        return None
    entries: list[CompactedMessage] = []
    visible: set[int] = set()
    by_id = {m.id: i for i, m in enumerate(prefix) if m.id is not None}
    for n, message in enumerate(snapshot["messages"]):
        index = by_id.get(message.id) if message.id is not None else None
        if (
            index is None
            and _is_summary_message(message)
            and message not in raw_messages
        ):
            entries.append(
                CompactedMessage(message, (), "summary", "persisted_snapshot", True)
            )
            continue
        if positions is not None:
            indices = positions[n]
            if (
                not isinstance(indices, list)
                or len(indices) != 1
                or type(indices[0]) is not int
                or not 0 <= indices[0] < count
            ):
                return None
            index = indices[0]
            if prefix[index].id != message.id:
                return None
        if index is None:
            matches = [i for i, m in enumerate(prefix) if m == message]
            if len(matches) != 1:
                return None
            index = matches[0]
        if index in visible:
            return None
        visible.add(index)
        entries.append(
            CompactedMessage(
                message,
                (_message_ref(index, prefix[index]),),
                "identity",
                "persisted_snapshot",
            )
        )
    missing = tuple(
        _message_ref(i, m) for i, m in enumerate(prefix) if i not in visible
    )
    summaries = sum(e.kind == "summary" for e in entries)
    if summaries > 1 or (missing and not summaries):
        return None
    return tuple(
        replace(e, sources=missing) if e.kind == "summary" else e for e in entries
    )


def _snapshot_preserves_required_content(
    snapshot: ContextCompactionSnapshot,
    raw_messages: Sequence[BaseMessage],
    registry: SourceRegistry | None = None,
    restored: tuple[CompactedMessage, ...] = (),
) -> bool:
    """Check legacy views for evidence older compaction layers could discard."""
    prefix_count = snapshot["source_message_count"]
    view = (*(e.rendered for e in restored), *raw_messages[prefix_count:])
    by_position = {
        e.sources[0].index: e.rendered for e in restored if e.kind != "summary"
    }
    user_index = next(
        (
            i
            for i in reversed(range(len(raw_messages)))
            if isinstance(raw_messages[i], HumanMessage)
        ),
        None,
    )
    current = raw_messages[user_index] if user_index is not None else None
    payloads: dict[tuple[str, str], list[list[str | dict]]] | None = None

    # A durable view is reconstructed from raw exceptions. Only payloads and
    # the current user can need renewed protection after a suffix edit.
    indexes: Sequence[int] = range(prefix_count)
    if registry and "revision" in snapshot:
        indexes = [i for i in registry.payload_indexes if i < prefix_count]
        if user_index is not None and user_index < prefix_count:
            indexes.append(user_index)

    for index in indexes:
        raw = raw_messages[index]
        saved = by_position.get(index)
        if isinstance(raw, ToolMessage) and isinstance(saved, ToolMessage):
            if (
                isinstance(saved.content, str)
                and saved.content in {"0", "null", "false", "{}", "[]"}
                and raw.content != saved.content
            ):
                return False
        if raw is not current and not (
            isinstance(raw, SystemMessage) or has_indispensable_payload(raw)
        ):
            continue
        if saved == raw:
            continue
        layout = attachment_content(raw) if isinstance(raw, HumanMessage) else None
        if layout is None:
            return False
        # Only a digest-verified view with both tools can omit a unique
        # historical injection. Image spans still require byte-for-byte copies.
        if (
            raw is not current
            and snapshot.get("history_digest")
            and layout.spans
            and registry is not None
            and all(
                span["injection_mode"] == "text"
                and span["file_id"] in registry.files.get(index, {})
                for span in layout.spans
            )
            and (
                saved is None
                or saved.additional_kwargs.get("_context_files")
                == registry.files[index]
            )
        ):
            continue
        if saved is not None or raw is current:
            saved_layout = (
                attachment_content(saved) if isinstance(saved, HumanMessage) else None
            )
            if (
                saved_layout is None
                or saved_layout.prompt != layout.prompt
                or saved_layout.visible_block != layout.visible_block
            ):
                return False
        # A historical message may be summarized after deduplication only if
        # every original payload still has an exact copy in the view.
        if not layout.spans:
            continue
        if payloads is None:
            payloads = {}
            for candidate in view:
                candidate_layout = (
                    attachment_content(candidate)
                    if isinstance(candidate, HumanMessage)
                    else None
                )
                if candidate_layout is not None:
                    for span in candidate_layout.spans:
                        identity = span["file_id"], span["injection_mode"]
                        payloads.setdefault(identity, []).append(
                            candidate_layout.payload(span)
                        )
        if any(
            layout.payload(span)
            not in payloads.get((span["file_id"], span["injection_mode"]), ())
            for span in layout.spans
        ):
            return False
    return True


def _upgrade_legacy(
    entry: CompactedMessage, registry: SourceRegistry
) -> CompactedMessage:
    message = entry.rendered
    content = str(message.content)
    metadata: dict[str, Any] = {"_offerpilot_context_compaction": "summary"}
    try:
        memory = TaskMemory.model_validate_json(content.removeprefix(SUMMARY_ENVELOPE))
    except ValueError:
        if "_task_memory_refs" in message.additional_kwargs:
            raise
    else:
        if not memory.references() <= registry.sources.keys():
            raise ValueError("Unavailable legacy evidence.")
        for item in memory.items():
            item.supersedes = [
                r for r in item.supersedes if r.startswith("constraint_")
            ]
        metadata["_task_memory_refs"] = sorted(memory.references())
        content = SUMMARY_ENVELOPE + memory.model_dump_json()
    return replace(
        entry, rendered=HumanMessage(content=content, additional_kwargs=metadata)
    )


def view_entries(
    raw_messages: Sequence[BaseMessage],
    snapshot: ContextCompactionSnapshot | None,
    registry: SourceRegistry | None = None,
) -> tuple[tuple[CompactedMessage, ...], bool]:
    rebuilt = False
    if snapshot is None:
        entries = _identity_entries(raw_messages)
    elif (
        restored := _snapshot_entries(snapshot, raw_messages)
    ) is None or not _snapshot_preserves_required_content(
        snapshot, raw_messages, registry, restored
    ):
        logger.debug(
            "Rebuilt a legacy compaction view from raw history to preserve required content."
        )
        entries, rebuilt = _identity_entries(raw_messages), True
    else:
        count = snapshot["source_message_count"]
        entries = (
            *restored,
            *_identity_entries(raw_messages[count:], start_index=count),
        )
    if registry and snapshot and "revision" not in snapshot:
        # Replay current deterministic policies on original messages, never stale rewrites.
        entries = tuple(
            replace(e, rendered=raw_messages[e.sources[0].index])
            if e.kind != "summary"
            else e
            for e in entries
        )
        # Early v2 records may lack derived IDs and used source-level replacements.
        try:
            entries = tuple(
                _upgrade_legacy(e, registry) if e.kind == "summary" else e
                for e in entries
            )
        except ValueError:
            entries, rebuilt = _identity_entries(raw_messages), True
    if registry and registry.deleted:
        entries = tuple(
            replace(
                e, rendered=registry.request_message(e.sources[0].index, e.rendered)
            )
            if e.kind != "summary"
            else e
            for e in entries
        )
    repaired = _repair_legacy_tool_calls(entries)
    return repaired, rebuilt or repaired != entries


def _without_rejected_tool_calls(message: AIMessage) -> AIMessage | None:
    rejected_ids = {call.get("id") for call in message.invalid_tool_calls}
    valid_ids = {call.get("id") for call in message.tool_calls}
    error = ContextCompactionError(
        "Invalid tool exchange: cannot safely identify rejected tool calls."
    )
    if (
        isinstance(message, AIMessageChunk)
        or any(not call_id or not call_id.strip() for call_id in rejected_ids)
        or len(rejected_ids) != len(message.invalid_tool_calls)
        or rejected_ids & valid_ids
    ):
        raise error
    known_ids = rejected_ids | valid_ids

    def keep_call(call_id: object) -> bool:
        if not isinstance(call_id, str) or call_id not in known_ids:
            raise error
        return call_id not in rejected_ids

    def keep_block(block: object) -> bool:
        if isinstance(block, dict) and block.get("type") == "non_standard":
            block = block.get("value")
        if not isinstance(block, dict):
            return True
        kind = block.get("type")
        if kind in ("function_call", "custom_tool_call"):
            return keep_call(block.get("call_id"))
        if kind == "tool_call":
            return keep_call(block.get("id"))
        if kind == "invalid_tool_call":
            call_id = block.get("id")
            if not isinstance(call_id, str) or call_id not in rejected_ids:
                raise error
            return False
        return True

    kwargs = dict(message.additional_kwargs)
    item_ids_key = "__openai_function_call_ids__"
    content = message.content
    if isinstance(content, list) and content:
        # Other providers can replay native tool blocks that this repair cannot reconcile.
        if not (
            message.response_metadata.get("object") == "response"
            or item_ids_key in kwargs
            or any(
                isinstance(block, dict) and block.get("type") == "function_call"
                for block in content
            )
        ):
            raise error
        content = [block for block in content if keep_block(block)]

    # The SDK falls back to raw Chat Completions calls when the typed lists are empty.
    if (raw_calls := kwargs.pop("tool_calls", None)) is not None:
        if not isinstance(raw_calls, list) or any(
            not isinstance(call, dict) for call in raw_calls
        ):
            raise error
        if calls := [call for call in raw_calls if keep_call(call.get("id"))]:
            kwargs["tool_calls"] = calls
    if kwargs.pop("function_call", None) is not None:
        # The deprecated single-call format has no call ID to reconcile.
        raise error

    # Responses v0 replays tool_outputs and uses the ID map to rebuild function items.
    if "tool_outputs" in kwargs:
        outputs = kwargs["tool_outputs"]
        if not isinstance(outputs, list):
            raise error
        kwargs["tool_outputs"] = [block for block in outputs if keep_block(block)]
    if item_ids_key in kwargs:
        item_ids = kwargs[item_ids_key]
        if not isinstance(item_ids, dict):
            raise error
        kwargs[item_ids_key] = {
            call_id: item_id
            for call_id, item_id in item_ids.items()
            if call_id not in rejected_ids
        }
    if (
        not content
        and not message.tool_calls
        and not any(
            kwargs.get(key) for key in ("reasoning", "refusal", "tool_outputs", "audio")
        )
    ):
        return None
    return message.model_copy(
        update={
            "content": content,
            "invalid_tool_calls": [],
            "additional_kwargs": kwargs,
        }
    )


def _repair_legacy_tool_calls(
    entries: tuple[CompactedMessage, ...],
) -> tuple[CompactedMessage, ...]:
    """Exclude rejected tool calls from old replies in the model view."""
    repaired = []
    for entry in entries:
        message = entry.rendered
        if isinstance(message, AIMessage) and message.invalid_tool_calls:
            if (rendered := _without_rejected_tool_calls(message)) is None:
                continue
            entry = replace(entry, rendered=rendered)
        repaired.append(entry)
    return tuple(repaired)


def model_messages_for_state(state: Mapping[str, Any]) -> list[BaseMessage]:
    """Build the reusable model view without mutating the raw graph messages."""
    raw = tuple(
        message
        for message in (state.get("messages") or ())
        if isinstance(message, BaseMessage)
    )
    entries, _ = view_entries(raw, read_snapshot(state, raw))
    return [entry.rendered for entry in entries]


__all__ = ["read_snapshot", "view_entries", "model_messages_for_state"]
