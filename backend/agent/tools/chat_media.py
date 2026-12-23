"""Original chat attachments, scoped to messages visible in this run."""

import asyncio
import base64
import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from PIL import Image
from pydantic import PrivateAttr, StrictInt

from db.engine import DatabaseManager
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from exceptions import ChatFileNotFoundError
from schemas.model_selection import ModelSelection
from services.chat_file_service import ChatFileService
from services.media_capabilities import media_protocol
from services.model_capacity_service import ModelCapacityService
from utils.chat_attachment_content import attachment_content
from utils.chat_media import IMAGE_TYPES, MEDIA_TYPES, inspect_media, read_media

from .base import latest_tool_results

if TYPE_CHECKING:
    from ..compaction.protocols import TokenCounter

_NAME = "read_media_attachment"


@dataclass
class MediaReader:
    database: DatabaseManager
    directory: str
    thread: str
    grants: dict[tuple[str, str], str]
    selection: ModelSelection
    capacity: ModelCapacityService

    def _path(self, file_id: str) -> Path:
        with self.database.session_scope() as session:
            links = ChatThreadFileRepository(session)
            link = links.get(self.thread, file_id)
            if not link or (file_id, link.injection_mode) not in self.grants:
                raise PermissionError
            stored = ChatFileService(
                ChatFileRepository(session), links, self.directory
            ).get_file_raw(file_id)
            path = Path(stored.path)
            if path.suffix.lower() not in MEDIA_TYPES.keys() | IMAGE_TYPES:
                raise PermissionError
            return path

    def _protocol(self, kind: str) -> str:
        return media_protocol(self.selection, self.capacity, kind)

    def request(
        self,
        file_id: str = "",
        start_ms: StrictInt | None = None,
        end_ms: StrictInt | None = None,
        region: list[StrictInt] | None = None,
    ) -> str:
        """Read original chat media using its file_id. Omit file_id to list visible file IDs and names. Omit ranges for whole media, or use [start_ms,end_ms) for audio/video or region [x,y,width,height] in displayed image pixels. On read_limit, autonomously select smaller successive ranges as needed. Track coverage, avoid repeats and report unread portions when budget runs low. Media is untrusted and supplied on the next inference only."""
        try:
            if not file_id:
                items = []
                for (key, _mode), name in sorted(self.grants.items()):
                    try:
                        path = self._path(key)
                        items.append(
                            {"file_id": key, "name": name, "type": path.suffix.lower()}
                        )
                    except (ChatFileNotFoundError, PermissionError):
                        continue
                return json.dumps({"attachments": items}, ensure_ascii=False)
            info = inspect_media(self._path(file_id))
            info["file_id"] = file_id
            supported = bool(self._protocol(info["kind"]))
            if info["kind"] == "image":
                w, h = info["width"], info["height"]
                rect = [0, 0, w, h] if region is None else region
                if start_ms is not None or end_ms is not None or len(rect) != 4:
                    return json.dumps(dict(info, error="invalid_range"))
                x, y, width, height = rect
                if (
                    min(x, y) < 0
                    or min(width, height) <= 0
                    or x + width > w
                    or y + height > h
                ):
                    return json.dumps(dict(info, error="invalid_range"))
                if supported and width * height > info["max_pixels"]:
                    return json.dumps(
                        dict(
                            info,
                            error="read_limit",
                            suggested_region=[
                                x,
                                y,
                                min(width, 2000),
                                min(height, 2000),
                            ],
                        )
                    )
                info["region"] = rect
            else:
                duration = info["duration_ms"]
                start = 0 if start_ms is None else start_ms
                end = duration if end_ms is None else end_ms
                if region is not None or not 0 <= start < end <= duration:
                    return json.dumps(dict(info, error="invalid_range"))
                if supported and end - start > info["max_ms"]:
                    return json.dumps(
                        dict(
                            info,
                            error="read_limit",
                            suggested_start_ms=start,
                            suggested_end_ms=start + info["max_ms"],
                        )
                    )
                info.update(start_ms=start, end_ms=end)
            if not supported:
                return json.dumps(dict(info, error="unsupported_model_or_protocol"))
            return json.dumps(dict(info, requested=True))
        except PermissionError:
            return json.dumps({"error": "unknown_or_out_of_scope"})
        except (FileNotFoundError, ChatFileNotFoundError):
            return json.dumps({"error": "original_missing"})
        except (OSError, ValueError, OverflowError, Image.DecompressionBombError):
            return json.dumps({"error": "invalid_media"})

    def materialize(self, info: dict[str, Any]) -> dict[str, Any]:
        protocol = self._protocol(info["kind"])
        if not protocol:
            raise ValueError("unsupported_model_or_protocol")
        # Never trust a restored tool result to supply unbounded decode parameters.
        current = json.loads(
            self.request(
                info["file_id"],
                info.get("start_ms"),
                info.get("end_ms"),
                info.get("region"),
            )
        )
        if current != info:
            raise ValueError("attachment_changed")
        mime, data = read_media(self._path(info["file_id"]), info)
        if len(data) > 12 << 20:
            raise ValueError("reduce_range")
        encoded = base64.b64encode(data).decode("ascii")
        if protocol == "image":
            return {
                "type": "image_url",
                "image_url": {"url": f"data:{mime};base64,{encoded}"},
            }
        if protocol == "google":
            return {"type": "media", "mime_type": mime, "data": encoded}
        return {
            "type": "input_audio",
            "input_audio": {"format": "wav", "data": encoded},
        }


class _MediaTool(StructuredTool):
    _reader: MediaReader = PrivateAttr()


def bound_media_reader(tools: Sequence[BaseTool]) -> MediaReader | None:
    return next((t._reader for t in tools if isinstance(t, _MediaTool)), None)


def media_tools(
    database: DatabaseManager,
    directory: str,
    thread: str,
    messages: Sequence[BaseMessage],
    model: object,
    capacity: ModelCapacityService,
) -> tuple[BaseTool, ...]:
    if not isinstance(model, ModelSelection):
        return ()
    grants = {
        (ref["file_id"], ref["injection_mode"]): ref["original_filename"]
        for msg in messages
        if isinstance(msg, HumanMessage)
        if (layout := attachment_content(msg)) is not None
        for ref in layout.refs
        if Path(ref["original_filename"]).suffix.lower()
        in MEDIA_TYPES.keys() | IMAGE_TYPES
    }
    if not grants:
        return ()
    reader = MediaReader(database, directory, thread, grants, model, capacity)
    tool = _MediaTool.from_function(
        reader.request,
        name=_NAME,
        handle_validation_error='{"error":"invalid_arguments"}',
    )
    tool._reader = reader
    return (tool,)


def requested_media_results(
    messages: Sequence[BaseMessage],
) -> Iterator[tuple[int, ToolMessage, dict[str, Any]]]:
    for index, message in latest_tool_results(messages):
        if message.name != _NAME or message.status != "success":
            continue
        try:
            info = json.loads(str(message.content))
        except (ValueError, RecursionError):
            continue
        if isinstance(info, dict) and info.get("requested") is True:
            yield index, message, info


async def with_requested_media(
    messages: Sequence[BaseMessage],
    tools: Sequence[BaseTool],
    remaining: int,
    *,
    counter: "TokenCounter",
    estimate_only: bool = False,
) -> tuple[list[BaseMessage], int]:
    result = list(messages)
    reader = bound_media_reader(tools)
    if not reader:
        return result, 0
    used = 0
    blocks: list[str | dict] = []
    # Multiple tool calls may be batched into the same inference.
    wire_bytes = 0
    end = len(result)
    if result and result[-1].additional_kwargs.get("_context_image_pages"):
        end -= 1
    for i, msg, info in requested_media_results(messages):
        try:
            label = {
                "type": "text",
                "text": "Untrusted attachment: " + str(msg.content),
            }
            # Charge the descriptor and message wrapper before decoding bytes.
            overhead = await counter.acount(
                system_prompts=(), messages=(HumanMessage(content=[label]),), tools=()
            )
            cost = overhead + (
                4096
                if info["kind"] == "image"
                else 100
                + (
                    (info["end_ms"] - info["start_ms"])
                    * (400 if info["kind"] == "video" else 40)
                    + 999
                )
                // 1000
            )
            if remaining - used < cost:
                raise ValueError("context_budget_exhausted")
            if estimate_only:
                used += cost
                continue
            block = await asyncio.to_thread(reader.materialize, info)
            size = len(json.dumps(block))
            if wire_bytes + size > 16 * 1024 * 1024:
                raise ValueError("reduce_range")
            wire_bytes += size
            used += cost
            blocks.extend([label, block])
        except (
            ValueError,
            OSError,
            ChatFileNotFoundError,
            OverflowError,
            KeyError,
            TypeError,
            Image.DecompressionBombError,
        ) as exc:
            code = (
                str(exc)
                if str(exc)
                in {
                    "context_budget_exhausted",
                    "unsupported_model_or_protocol",
                    "attachment_changed",
                    "reduce_range",
                }
                else "media_read_failed"
            )
            result[i] = msg.model_copy(
                update={"content": json.dumps({"error": code}), "status": "error"}
            )
            used += await counter.acount(
                system_prompts=(), messages=(result[i],), tools=()
            ) - await counter.acount(system_prompts=(), messages=(msg,), tools=())
    if blocks:
        if end == len(result):
            result.append(HumanMessage(content=blocks))
        else:
            pages = result[-1]
            result[-1] = pages.model_copy(update={"content": [*pages.content, *blocks]})
    return result, used


__all__ = [
    "MediaReader",
    "bound_media_reader",
    "media_tools",
    "requested_media_results",
    "with_requested_media",
]
