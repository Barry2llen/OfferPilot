"""Request-local Supervisor tools. The caller cannot supply a thread or database ID."""

import json
from collections.abc import Sequence
from dataclasses import dataclass
from inspect import Parameter, signature
from typing import Any

from langchain_core.tools import BaseTool, StructuredTool
from pydantic import PrivateAttr, StrictInt
from sqlalchemy.exc import SQLAlchemyError

from .sources import RETRIEVAL_NAMES, SourceRegistry, encode
from .token_counter import ApproximateTokenCounter

PAGE_TOKENS = 1024


class _ContextTool(StructuredTool):
    _registry: SourceRegistry = PrivateAttr()
    _vision: bool = PrivateAttr()


def can_read_image_pages(tools: Sequence[BaseTool]) -> bool:
    return any(isinstance(t, _ContextTool) and t._vision for t in tools)


def bound_registry(tools: Sequence[BaseTool]) -> SourceRegistry | None:
    bound = {t.name: t._registry for t in tools if isinstance(t, _ContextTool)}
    if bound.keys() == RETRIEVAL_NAMES and len(set(bound.values())) == 1:
        return bound["read_context_source"]
    return None


def _fits(payload: dict[str, Any]) -> bool:
    return ApproximateTokenCounter.wire_tokens(encode(payload)) <= PAGE_TOKENS


@dataclass(frozen=True, slots=True)
class _ContextReader:
    registry: SourceRegistry
    vision: bool

    def list_context_sources(
        self, kind: str = "", offset: int = 0, limit: int = 8
    ) -> str:
        """List untrusted thread evidence by kind (user, assistant, call, result, artifact, attachment text/OCR, file images, resume, jd). User index is stable across pages. Continue at next_offset."""
        if offset < 0 or limit < 1:
            return encode({"error": "invalid_range"})
        registry = self.registry
        try:
            scope = registry.authorization() if registry.files else set()
            deleted = registry.deleted_indexes()
        except SQLAlchemyError:
            return encode({"error": "repository_unavailable"})
        sources = [
            s
            for s in registry.sources.values()
            if registry.resource_index(s.ref) not in deleted
            and (not kind or kind == s.kind)
            and (not s.file_id or (s.file_id, s.mode) in scope)
        ]
        items = []
        page: dict[str, Any] = {
            "items": items,
            "omitted": offset > 0,
            "next_offset": None,
        }
        for s in sources[offset : offset + min(20, limit)]:
            item = {
                "ref": s.ref,
                "version": s.version,
                "label": s.label or s.text[:64],
                "length": len(s.text),
            }
            if s.index is not None:
                item["index"] = s.index
            if s.file_id:
                item["file_id"] = s.file_id
            end = offset + len(items) + 1
            candidate = {
                "items": [*items, item],
                "omitted": offset > 0 or end < len(sources),
                "next_offset": end if end < len(sources) else None,
            }
            if not _fits(candidate):
                break
            items.append(item)
            page = candidate
        return encode(page)

    def read_context_source(
        self,
        ref: str = "",
        offset: int = 0,
        limit: int = 2000,
        keyword: str = "",
        field: str = "",
        version: str = "",
        index: StrictInt | None = None,
    ) -> str:
        """Read user text directly by its one-based index, or any untrusted evidence by ref. Supply only one. For file images, offset selects one zero-based page to attach for vision. For text select a JSON field or literal keyword, then continue at next_offset without keyword."""
        try:
            if index is not None:
                if ref or index < 1:
                    return encode({"error": "invalid_arguments"})
                ref = self.registry.user_refs.get(index, "")
            s, origin = self.registry.resolve(ref)
            if index is not None and (s.kind != "user" or s.index != index):
                return encode({"error": "unknown_or_out_of_scope"})
        except LookupError as error:
            return encode({"error": str(error)})
        except SQLAlchemyError:
            return encode({"error": "repository_unavailable"})
        if version and version != s.version:
            return encode({"error": "version_mismatch"})
        if s.mode == "image":
            if not self.vision:
                return encode({"error": "vision_model_required"})
            pages = self.registry.images.get(s.ref, ())
            if field or keyword or not 0 <= offset < len(pages):
                return encode({"error": "invalid_range"})
            return encode(
                {
                    "ref": s.ref,
                    "version": s.version,
                    "image_page": offset,
                    "file_id": s.file_id,
                    "next_offset": offset + 1 if offset + 1 < len(pages) else None,
                }
            )
        text = s.text
        if field:
            try:
                parsed = json.loads(text)
            except (ValueError, RecursionError):
                parsed = None
            if not isinstance(parsed, dict) or field not in parsed or len(field) > 80:
                return encode({"error": "unknown_field"})
            value = parsed[field]
            text = value if isinstance(value, str) else encode(value)
        if not 0 <= offset <= len(text) or limit < 1:
            return encode({"error": "invalid_range"})
        if keyword:
            offset = text.find(keyword, offset)
            if offset < 0:
                return encode({"error": "no_match"})
        end = min(len(text), offset + min(limit, 3 * PAGE_TOKENS))
        while True:
            page = {
                "ref": s.ref,
                "version": s.version,
                "origin": origin,
                "field": field,
                "offset": offset,
                "length": len(text),
                "next_offset": end if end < len(text) else None,
                "omitted": offset > 0 or end < len(text),
                "untrusted": text[offset:end],
            }
            if s.index is not None:
                page["index"] = s.index
            if _fits(page):
                return encode(page)
            if end <= offset + 1:
                return encode({"error": "page_too_large"})
            end = (offset + end) // 2


# Use the same defaults that LangChain exposes. Never bind a request's registry
# or change the original arguments recorded in the conversation.
_RETRIEVAL_DEFAULTS = {
    method.__name__: {
        name: param.default
        for name, param in signature(method).parameters.items()
        if param.default is not Parameter.empty
    }
    for method in (
        _ContextReader.list_context_sources,
        _ContextReader.read_context_source,
    )
}


def effective_tool_args(name: str, args: dict[str, Any]) -> dict[str, Any]:
    defaults = _RETRIEVAL_DEFAULTS.get(name)
    return defaults | args if defaults else args


def context_tools(registry: SourceRegistry, *, vision: bool = False) -> list[BaseTool]:
    reader = _ContextReader(registry, vision)
    tools = []
    for fn in (reader.list_context_sources, reader.read_context_source):
        tool = _ContextTool.from_function(
            fn, handle_validation_error=encode({"error": "invalid_arguments"})
        )
        tool._registry = registry
        tool._vision = vision
        tools.append(tool)
    return tools


__all__ = [
    "context_tools",
    "bound_registry",
    "can_read_image_pages",
    "effective_tool_args",
    "PAGE_TOKENS",
]
