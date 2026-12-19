"""Best-effort recovery of selected source text inside an unrestricted handoff."""

import json
import re
from collections.abc import Sequence
from html import escape

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from pydantic import ValidationError

from schemas.query import QueryRequest
from utils.chat_attachment_content import attachment_content
from utils.message_content import extract_text_content

from .sources import SourceRegistry, is_input, sensitive

SHORT_INPUT_CHARS = 512

# Only consume recognizable selection markers. Prose needs no parser.
_INPUT = re.compile(
    r"<user_input\b([^<>]{0,160}?)(?:\s*/>|>(?:(?!<user_input\b|</user_input>).)*</user_input>)",
    re.DOTALL,
)
_INDEX = re.compile(r"""\bindex\s*=\s*["']?([1-9][0-9]{0,9})(?=["'\s]|$)""")


def user_text(m: BaseMessage) -> str:
    if isinstance(m, HumanMessage):
        if layout := attachment_content(m):
            return layout.prompt
        if m.additional_kwargs.get("attachments"):
            return str(m.additional_kwargs.get("display_content", ""))
    return extract_text_content(m.content)


def input_limit(tokens: int) -> int:
    for threshold, limit in (
        (2000, 12),
        (4000, 20),
        (8000, 32),
        (16000, 48),
        (32000, 64),
    ):
        if tokens < threshold:
            return limit
    return 80


def _query_fields(question: dict, result: ToolMessage) -> list[tuple[str, str]]:
    try:
        data = json.loads(user_text(result))
    except (ValueError, RecursionError):
        return []
    if isinstance(result.artifact, dict):
        try:
            question = QueryRequest.model_validate(result.artifact).model_dump()
        except ValidationError:
            pass  # Legacy artifacts can contain only part of the request.
    title = question.get("question")
    if not isinstance(data, dict) or not isinstance(title, str) or not title.strip():
        return []
    fields = [("question", title.strip())]
    options = question.get("options") or []
    selected = data.get("selected_options") or []
    if not isinstance(options, list) or not isinstance(selected, list):
        return []
    # The query tool strips whitespace from request text before the user sees it.
    labels = {
        option_id.strip(): label.strip()
        for option in options
        if isinstance(option, dict)
        and isinstance(option_id := option.get("id"), str)
        and isinstance(label := option.get("label"), str)
    }
    for item in selected:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return []
        label = labels.get(item["id"])
        if not label or label != item.get("label"):
            return []
        fields.append(("selection", label))
    for key in ("free_text", "note"):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            fields.append((key, value))
    return fields if len(fields) > 1 else []


def _escape(text: str) -> str:
    return escape(text, quote=False).replace("\r", "&#13;")


def _queries(prefix: Sequence[BaseMessage]) -> dict[int, str]:
    calls = {}
    records = {}
    index = 0
    for m in prefix:
        if isinstance(m, AIMessage):
            calls = {
                c["id"]: c["args"]
                for c in m.tool_calls
                if c["name"] == "query" and c.get("id")
            }
        elif is_input(m):
            index += 1
            if not isinstance(m, ToolMessage):
                calls.clear()
                continue
            question = calls.pop(m.tool_call_id, None)
            if question is None:
                continue
            fields = _query_fields(question, m)
            if fields and not any(sensitive(value) for _, value in fields):
                body = "".join(
                    f"<{tag}>{_escape(value)}</{tag}>" for tag, value in fields
                )
                records[index] = (
                    f'<user_input index="{index}" type="query">{body}</user_input>'
                )
    return records


def query_history(prefix: Sequence[BaseMessage]) -> str:
    """Include mandatory records in the fixed cost before generation."""
    queries = _queries(prefix)
    return (
        "<user_history>\n" + "\n".join(queries.values()) + "\n</user_history>\n"
        if queries
        else ""
    )


def _selected(text: str) -> set[int]:
    return {
        int(m[1])
        for record in _INPUT.finditer(text)
        if (m := _INDEX.search(record[1])) and "query" not in record[1]
    }


def normalize_summary(
    text: str,
    prefix: Sequence[BaseMessage],
    allowance: int,
    *,
    previous_count: int = 0,
    prior: str | None = None,
    registry: SourceRegistry | None = None,
) -> str:
    """Merge the model's ordinary selections with all source-backed query decisions."""
    records = _queries(prefix)
    selected = _selected(text)
    prior_indexes = _selected(prior or "")
    limit = input_limit(allowance)
    added = 0
    for index, m in enumerate((m for m in prefix if is_input(m)), 1):
        if added >= limit:
            break
        if index not in selected or isinstance(m, ToolMessage):
            continue
        if index <= previous_count and index not in prior_indexes:
            continue
        if registry is not None:
            ref = registry.user_refs.get(index)
            if not ref or ref not in registry.sources:
                continue
            source = registry.sources[ref].text
        else:
            source = user_text(m)
            if sensitive(source):
                continue
        if source and len(source) <= SHORT_INPUT_CHARS:
            line = f'<user_input index="{index}">{_escape(source)}</user_input>'
        else:
            line = f'<user_input index="{index}"/>'
        records[index] = line
        added += 1

    body = "\n".join(records[i] for i in sorted(records))
    # Old handoffs may use a wrapper. Replace its recognized records without
    # requiring a root, a particular section order, or even valid XML.
    prose = _INPUT.sub("", text)
    if not body:
        return re.sub(r"<user_history>\s*</user_history>", "", prose)
    if "<user_history>" in prose:
        return prose.replace("<user_history>", "<user_history>" + body, 1)
    return "<user_history>\n" + body + "\n</user_history>\n" + prose


__all__ = [
    "SHORT_INPUT_CHARS",
    "input_limit",
    "normalize_summary",
    "query_history",
    "user_text",
]
