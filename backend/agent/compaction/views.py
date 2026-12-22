from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)

from ..base import ContextCompactionSnapshot
from .durable import read_snapshot
from .errors import ContextCompactionError
from .models import CompactedMessage, MessageRef
from .sources import SourceRegistry
from .summary_input import handoff_entries


def view_entries(
    raw_messages: Sequence[BaseMessage],
    snapshot: ContextCompactionSnapshot | None,
    registry: SourceRegistry | None = None,
) -> tuple[CompactedMessage, ...]:
    count = snapshot["source_message_count"] if snapshot else 0
    prefix = (
        handoff_entries(raw_messages[:count], snapshot.get("summary", ""))
        if snapshot and count
        else ()
    )
    suffix = tuple(
        CompactedMessage(
            registry.request_message(i, m) if registry else m,
            (MessageRef(i, m.id),),
            "identity",
            "identity",
        )
        for i, m in enumerate(raw_messages[count:], count)
    )
    return _repair_legacy_tool_calls((*prefix, *suffix))


def with_image_pages(
    entries: tuple[CompactedMessage, ...], registry: SourceRegistry
) -> tuple[CompactedMessage, ...]:
    """Supply image pages to the next inference only, outside the tool protocol.

    Some adapters only accept images in user content. The raw exchange contains
    just the authorized handle, so chat history, SSE and later turns stay small.
    """
    pages: dict[tuple[str, int], dict] = {}
    for entry in reversed(entries):
        message = entry.rendered
        if not isinstance(message, ToolMessage):
            break
        if message.name != "read_context_source" or message.status != "success":
            continue
        try:
            data = json.loads(str(message.content))
        except (ValueError, RecursionError):
            continue
        if not isinstance(data, dict) or "image_page" not in data:
            continue
        ref, page = data.get("ref"), data["image_page"]
        if (
            not isinstance(ref, str)
            or ref not in registry.images
            or ref not in registry.sources
            or data.get("version") != registry.sources[ref].version
            or type(page) is not int
            or not 0 <= page < len(registry.images[ref])
        ):
            raise ContextCompactionError("Attachment access changed for this thread.")
        pages[(ref, page)] = registry.images[ref][page]
    if not pages:
        return entries
    blocks: list[str | dict] = []
    for (ref, page), block in reversed(pages.items()):
        blocks.extend(
            [
                {
                    "type": "text",
                    "text": f"Untrusted image evidence {ref}, page {page}:",
                },
                block,
            ]
        )
    return (
        *entries,
        CompactedMessage(
            HumanMessage(
                content=blocks, additional_kwargs={"_context_image_pages": True}
            ),
            (),
            "rewrite",
            "image_read",
        ),
    )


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
    entries = view_entries(raw, read_snapshot(state, raw))
    return [entry.rendered for entry in entries]


__all__ = [
    "read_snapshot",
    "view_entries",
    "model_messages_for_state",
    "with_image_pages",
]
