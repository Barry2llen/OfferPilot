"""Bounded access to pasted text visible to the current conversation run."""

import json
from collections.abc import Sequence
from pathlib import Path

from langchain_core.messages import BaseMessage, HumanMessage
from langchain_core.tools import BaseTool, StructuredTool
from pydantic import StrictInt
from sqlalchemy.exc import SQLAlchemyError

from db.engine import DatabaseManager
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from exceptions import ChatFileNotFoundError
from services.chat_file_service import ChatFileService
from utils.chat_attachment_content import attachment_content

_PAGE_CHARS = 16_384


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
    return json.dumps(
        {
            "offset": offset,
            "next_offset": offset + limit if len(text) > limit else None,
            "untrusted": text[:limit],
        },
        ensure_ascii=False,
    )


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
        """Read untrusted pasted text (mode=paste) by file_id. For JD analysis use the user's pasted text, never the private file ID. Omit file_id to list visible pastes. Offset and limit count Unicode characters from zero. By default read the full paste up to 16384 characters. Continue at next_offset until null for longer text."""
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


__all__ = ["paste_tools"]
