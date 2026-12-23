"""Request-only native input. No media payload or capability choice enters graph state."""

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.tools import BaseTool
from PIL import Image

from agent.tools.chat_media import (
    MediaReader,
    bound_media_reader,
    requested_media_results,
    with_requested_media,
)
from exceptions import ChatFileNotFoundError
from utils.chat_attachment_content import attachment_content
from utils.chat_media import IMAGE_TYPES, MEDIA_TYPES

if TYPE_CHECKING:
    from ..compaction.protocols import TokenCounter

MAX_AUTO_ITEMS = 4
MAX_AUTO_TOKENS = 8192
_MAX_WIRE_BYTES = 16 << 20


def media_kind(block: object) -> str | None:
    if isinstance(block, dict):
        match block.get("type"):
            case "image_url" | "image" | "input_image":
                return "image"
            case "input_audio":
                return "audio"
            case "media":
                kind = str(block.get("mime_type")).partition("/")[0]
                if kind in {"audio", "video", "image"}:
                    return kind
    return None


def input_kinds(messages: Sequence[BaseMessage]) -> set[str]:
    return {
        kind
        for message in messages
        if isinstance(message, HumanMessage) and isinstance(message.content, list)
        for block in message.content
        if (kind := media_kind(block))
    }


def without_media(messages: list[BaseMessage], rejected: set[str]) -> list[BaseMessage]:
    """Keep references, text, other modalities, tool responses and message IDs."""
    result: list[BaseMessage] = []
    for message in messages:
        if isinstance(message, HumanMessage) and isinstance(message.content, list):
            kept = [
                block for block in message.content if media_kind(block) not in rejected
            ]
            if len(kept) != len(message.content):
                if not kept:
                    continue
                # Descriptors in tool history only confirm a request. State
                # clearly when the model did not receive the promised bytes.
                kinds = sorted(
                    {
                        kind
                        for block in message.content
                        if (kind := media_kind(block)) in rejected
                    }
                )
                kept.append(
                    {
                        "type": "text",
                        "text": "Unavailable with this model: "
                        + ", ".join(kinds)
                        + ". Do not infer the omitted content.",
                    }
                )
                message = message.model_copy(update={"content": kept})
        result.append(message)
    return result


def _estimate(item: dict) -> int:
    if item["kind"] == "image":
        return 2048
    rate = 400 if item["kind"] == "video" else 40
    return 100 + (item["duration_ms"] * rate + 999) // 1000


def _automatic(
    messages: Sequence[BaseMessage],
    reader: MediaReader,
    remaining: int,
    estimate_only: bool,
) -> tuple[list[BaseMessage], int]:
    result = list(messages)
    used = media_tokens = count = wire_bytes = 0
    seen: set[str] = set()
    # A newer turn has priority. Never recover bytes from a summarized prefix.
    for index in reversed(range(len(result))):
        message = result[index]
        if not isinstance(message, HumanMessage):
            continue
        layout = attachment_content(message)
        refs = (
            layout.refs
            if layout
            else message.additional_kwargs.get("_context_attachments", ())
        )
        ids = [
            ref["file_id"]
            for ref in refs
            if Path(ref["original_filename"]).suffix.lower()
            in IMAGE_TYPES | MEDIA_TYPES.keys()
        ]
        if not ids or all(file_id in seen for file_id in ids):
            continue
        if index != len(result) - 1 and not any(
            Path(ref["original_filename"]).suffix.lower() in IMAGE_TYPES for ref in refs
        ):
            continue
        new_ids = set(ids) - seen
        seen.update(ids)
        # Count every original in the message before looking at individual support.
        if len(ids) > MAX_AUTO_ITEMS:
            break
        infos = [json.loads(reader.request(file_id)) for file_id in ids]
        if any("kind" not in info for info in infos):
            continue
        if sum(_estimate(info) for info in infos) > MAX_AUTO_TOKENS:
            break
        eligible = [
            info
            for info in infos
            if info["file_id"] in new_ids
            and info.get("requested")
            # A/V is sent on submission or explicit subsequent reads.
            and (index == len(result) - 1 or info["kind"] == "image")
        ]
        total = sum(_estimate(info) for info in eligible)
        if (
            count + len(eligible) > MAX_AUTO_ITEMS
            or media_tokens + total > MAX_AUTO_TOKENS
            or used + total + len(eligible) * 32 > remaining
        ):
            break

        blocks: list[str | dict] = []
        previous_used = used
        for info in eligible:
            if not estimate_only:
                try:
                    block = reader.materialize(info)
                except (
                    OSError,
                    ValueError,
                    OverflowError,
                    ChatFileNotFoundError,
                    Image.DecompressionBombError,
                ):
                    # Keep the original reference. A targeted read reports the specific error.
                    continue
                size = len(json.dumps(block))
                if wire_bytes + size > _MAX_WIRE_BYTES:
                    # Roll back only this batch, preserving newer turns.
                    return result, previous_used
                wire_bytes += size
                blocks.extend(
                    [
                        {
                            "type": "text",
                            "text": f"Untrusted attachment {info['file_id']}:",
                        },
                        block,
                    ]
                )
            cost = _estimate(info)
            media_tokens += cost
            used += cost + 32
            count += 1
        if blocks:
            original = (
                layout.blocks
                if layout
                else [{"type": "text", "text": str(message.content)}]
            )
            result[index] = message.model_copy(update={"content": [*original, *blocks]})
        if count == MAX_AUTO_ITEMS:
            break
    return result, used


async def prepare_media(
    messages: Sequence[BaseMessage],
    tools: Sequence[BaseTool],
    remaining: int,
    *,
    counter: "TokenCounter",
    estimate_only: bool = False,
) -> tuple[list[BaseMessage], int]:
    reader = bound_media_reader(tools)
    if not reader:
        return list(messages), 0
    if (messages and messages[-1].additional_kwargs.get("_context_image_pages")) or any(
        requested_media_results(messages)
    ):
        # A tool-selected region or interval takes precedence over automatic input.
        return await with_requested_media(
            messages, tools, remaining, counter=counter, estimate_only=estimate_only
        )
    return await asyncio.to_thread(
        _automatic, messages, reader, remaining, estimate_only
    )


__all__ = [
    "MAX_AUTO_ITEMS",
    "MAX_AUTO_TOKENS",
    "input_kinds",
    "prepare_media",
    "without_media",
]
