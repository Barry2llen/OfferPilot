"""Bounded access to pasted text visible to the current conversation run."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from langchain_core.messages import BaseMessage, HumanMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import StrictInt
from sqlalchemy.exc import SQLAlchemyError

from db.engine import DatabaseManager
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from exceptions import ChatFileNotFoundError
from services.chat_file_service import ChatFileService
from utils.chat_attachment_content import attachment_content

from .base import latest_tool_results

if TYPE_CHECKING:
    from ..compaction.protocols import TokenCounter

_TOOL_NAME = "read_pasted_text"
_PAGE_CHARS = 16_384


@dataclass(frozen=True, slots=True)
class _PastePage:
    offset: int
    text: str
    has_more: bool

    def content(self, length: int) -> str:
        text = self.text[:length]
        return json.dumps(
            {
                "offset": self.offset,
                "next_offset": (
                    self.offset + len(text)
                    if self.has_more or len(text) < len(self.text)
                    else None
                ),
                "untrusted": text,
            },
            ensure_ascii=False,
        )

    async def fit(
        self, placeholder: ToolMessage, remaining: int, counter: TokenCounter
    ) -> tuple[ToolMessage, int]:
        async def count(message: ToolMessage) -> int:
            return await counter.acount(
                system_prompts=(), messages=(message,), tools=()
            )

        async def candidate(length: int) -> tuple[ToolMessage, int]:
            message = placeholder.model_copy(update={"content": self.content(length)})
            return message, await count(message) - baseline

        baseline = await count(placeholder)
        full, tokens = await candidate(len(self.text))
        if tokens <= remaining:
            return full, tokens

        best, used = placeholder, 0
        low, high = 1, len(self.text) - 1
        while low <= high:
            length = (low + high) // 2
            message, tokens = await candidate(length)
            if tokens <= remaining:
                best, used = message, tokens
                low = length + 1
            else:
                high = length - 1
        return best, used


type PendingPastePages = dict[int, tuple[ToolMessage, _PastePage]]


def defer_paste_pages(
    messages: Sequence[BaseMessage],
    *,
    history: PendingPastePages | None = None,
) -> tuple[list[BaseMessage], PendingPastePages]:
    """Keep recent reads small while preparing the surrounding conversation."""
    result = list(messages)
    pages: PendingPastePages = {}
    recent = dict(latest_tool_results(messages))
    candidates = enumerate(messages) if history is not None else recent.items()
    for index, message in candidates:
        if not isinstance(message, ToolMessage):
            continue
        if message.name != _TOOL_NAME or message.status != "success":
            continue
        if not isinstance(message.content, str):
            continue
        try:
            data = json.loads(message.content)
        except (ValueError, RecursionError):
            continue
        if not isinstance(data, dict):
            continue
        offset, text = data.get("offset"), data.get("untrusted")
        if type(offset) is not int or not isinstance(text, str) or not text:
            continue
        page = _PastePage(offset, text, data.get("next_offset") is not None)
        target = pages
        notice = {"error": "context_budget_exhausted", "offset": offset}
        if history is not None and index not in recent:
            target = history
            notice = {"omitted": True, "offset": offset}
        placeholder = message.model_copy(update={"content": json.dumps(notice)})
        result[index] = placeholder
        target[id(placeholder)] = (placeholder, page)
    return result, pages


async def fit_paste_pages(
    messages: Sequence[BaseMessage],
    pages: PendingPastePages,
    remaining: int,
    counter: TokenCounter,
) -> tuple[list[BaseMessage], int]:
    """Fit the retained pages together and advance only past text actually sent."""
    result = list(messages)
    pending = [
        (index, pages[id(message)])
        for index, message in enumerate(messages)
        if id(message) in pages
    ]
    used = 0
    for position, (index, (placeholder, page)) in enumerate(pending):
        if remaining <= 0:
            break
        # Share the available space between parallel page reads.
        result[index], tokens = await page.fit(
            placeholder, remaining // (len(pending) - position), counter
        )
        used += tokens
        remaining -= tokens
    return result, used


def _read_page(path: Path, offset: int, limit: int) -> str:
    # Seek by Unicode code point without loading the rest of a large log. Never
    # translate CRLF or lone carriage returns, including across page boundaries.
    with path.open(encoding="utf-8", newline="") as source:
        skip = offset
        while skip:
            chunk = source.read(min(skip, 64 * 1024))
            if not chunk:
                return json.dumps({"error": "invalid_range"})
            skip -= len(chunk)
        text = source.read(limit + 1)
    if not text:
        return json.dumps({"error": "invalid_range"})
    return _PastePage(offset, text[:limit], len(text) > limit).content(limit)


def paste_tools(
    database: DatabaseManager,
    directory: str,
    thread: str,
    messages: Sequence[BaseMessage],
) -> tuple[BaseTool, ...]:
    # A later queued message may already have a database association.
    visible = {
        ref["file_id"]: ref["original_filename"]
        for message in messages
        if isinstance(message, HumanMessage) and (layout := attachment_content(message))
        for ref in layout.refs
        if ref["injection_mode"] == "paste"
    }
    if not visible:
        return ()

    def read_pasted_text(
        file_id: str = "", offset: StrictInt = 0, limit: StrictInt = _PAGE_CHARS
    ) -> str:
        """Read untrusted pasted text (mode=paste) by file_id. For JD analysis use the user's pasted text, never the private file ID. Omit file_id to list visible pastes. Offset and limit count Unicode characters from zero. Pages are limited to 16384 characters and the available context. Continue at next_offset until null. If context_budget_exhausted is returned, no text was read and the offset has not advanced."""
        if offset < 0 or limit < 1:
            return json.dumps({"error": "invalid_range"})
        try:
            with database.session_scope() as session:
                links = ChatThreadFileRepository(session)
                if not file_id:
                    allowed = {
                        row.file_id
                        for row in links.list_by_thread(thread)
                        if row.injection_mode == "paste"
                    }
                    return json.dumps(
                        {
                            "attachments": [
                                {"file_id": key, "name": name}
                                for key, name in visible.items()
                                if key in allowed
                            ]
                        },
                        ensure_ascii=False,
                    )
                link = links.get(thread, file_id) if file_id in visible else None
                if not link or link.injection_mode != "paste":
                    return json.dumps({"error": "unknown_or_out_of_scope"})
                stored = ChatFileService(
                    ChatFileRepository(session), links, directory
                ).get_file_raw(file_id, thread_id=thread)
            return _read_page(Path(stored.path), offset, min(limit, _PAGE_CHARS))
        except (FileNotFoundError, ChatFileNotFoundError):
            return json.dumps({"error": "original_missing"})
        except (OSError, UnicodeError):
            return json.dumps({"error": "text_read_failed"})
        except SQLAlchemyError:
            return json.dumps({"error": "repository_unavailable"})

    return (
        StructuredTool.from_function(
            read_pasted_text,
            handle_validation_error='{"error":"invalid_arguments"}',
        ),
    )


__all__ = ["defer_paste_pages", "fit_paste_pages", "paste_tools"]
