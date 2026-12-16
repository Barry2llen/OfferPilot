"""Validate generated history before accepting or restoring a handoff."""

import json
import re
from collections.abc import Sequence
from html import escape
from xml.etree import ElementTree as ET

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from .summary_input import attachment_files, is_input, user_text

_SECTIONS = {
    "goal",
    "user_history",
    "requirements",
    "context",
    "decisions",
    "attachments",
    "progress",
    "blockers",
    "continuation",
}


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
    title = question.get("question")
    if not isinstance(data, dict) or not isinstance(title, str) or not title.strip():
        return []
    fields = [("question", title)]
    options = question.get("options") or []
    selected = data.get("selected_options") or []
    if not isinstance(options, list) or not isinstance(selected, list):
        return []
    labels = {
        o["id"]: o.get("label")
        for o in options
        if isinstance(o, dict) and isinstance(o.get("id"), str)
    }
    for item in selected:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            return []
        label = labels.get(item["id"])
        if (
            not isinstance(label, str)
            or not label.strip()
            or label != item.get("label")
        ):
            return []
        fields.append(("selection", label))
    for key, tag in (("free_text", "answer"), ("note", "note")):
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            fields.append((tag, value))
    return fields if len(fields) > 1 else []


def _inputs(prefix: Sequence[BaseMessage]) -> list[str | list[tuple[str, str]]]:
    calls = {}
    inputs = []
    for m in prefix:
        if isinstance(m, AIMessage):
            calls = {c["id"]: c["args"] for c in m.tool_calls if c["name"] == "query"}
        elif is_input(m):
            if isinstance(m, ToolMessage):
                inputs.append(_query_fields(calls.pop(m.tool_call_id, {}), m))
            else:
                inputs.append(user_text(m))
    return inputs


def parse_summary(text: str, count: int) -> ET.Element | None:
    if re.search(r"<!|<\?|\x00", text):
        return None
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError):
        return None
    if (
        root.tag != "summary"
        or len(root) != len(_SECTIONS)
        or {n.tag for n in root} != _SECTIONS
        or root.find("./*/*/*/*/*/*") is not None
        or any(len(list(root.iter(tag))) != 1 for tag in (*_SECTIONS, "summary"))
    ):
        return None
    history = root.find("user_history")
    files = root.find("attachments")
    assert history is not None and files is not None
    for parent, tag in ((history, "user_input"), (files, "attachment")):
        if (
            parent.attrib
            or (parent.text or "").strip()
            or len(list(root.iter(tag))) != len(parent)
            or any(n.tag != tag or (n.tail or "").strip() for n in parent)
        ):
            return None
    seen = set()
    for node in files:
        fid = node.get("id")
        if not fid or fid in seen or len(node) or set(node.attrib) != {"id", "name"}:
            return None
        seen.add(fid)
    previous = 0
    for node in history:
        value = node.get("index", "")
        if (
            not re.fullmatch("[1-9][0-9]{0,9}", value)
            or not previous < int(value) <= count
        ):
            return None
        previous = int(value)
        if node.attrib == {"index": value, "type": "query"}:
            if (node.text or "").strip() or any(
                child.tag not in {"question", "selection", "answer", "note"}
                or child.attrib
                or len(child)
                or (child.tail or "").strip()
                for child in node
            ):
                return None
        elif (
            node.attrib != {"index": value}
            or len(node)
            or not (node.text or "").strip()
        ):
            return None
    return root


def normalize_summary(
    text: str,
    prefix: Sequence[BaseMessage],
    allowance: int,
    *,
    restore: bool = True,
    previous_count: int = 0,
    previous_indexes: frozenset[int] = frozenset(),
) -> str | None:
    inputs = _inputs(prefix)
    root = parse_summary(text, len(inputs))
    if root is None:
        return None
    nodes = root.findall("user_history/user_input")
    if len(nodes) > input_limit(allowance):
        return None
    files = root.find("attachments")
    assert files is not None
    names = attachment_files(prefix)
    notes = {}
    for item in files:
        fid = item.attrib["id"]
        if names.get(fid) != item.get("name"):
            return None
        notes[fid] = item.text
    files.clear()
    for fid, name in names.items():
        ET.SubElement(files, "attachment", id=fid, name=name).text = notes.get(fid)
    ordinary = []
    for node in nodes:
        index = int(node.attrib["index"])
        if index <= previous_count and index not in previous_indexes:
            return None
        source = inputs[index - 1]
        if isinstance(source, str):
            if node.get("type"):
                return None
            ordinary.append((node, source))
        else:
            if node.get("type") != "query" or not source:
                return None
            node[:] = []
            node.text = None
            for tag, value in source:
                ET.SubElement(node, tag).text = value
    remaining = max(0, allowance * 3 - len(ET.tostring(root, encoding="utf-8")))
    for node, original in ordinary:
        if (
            not restore
            or not original.strip()
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", original)
        ):
            continue
        extra = len(escape(original, quote=False).encode()) - len(
            escape(node.text or "", quote=False).encode()
        )
        if extra <= 0 or (
            len(original.encode()) <= allowance * 3 // max(2, len(nodes))
            and extra <= remaining
        ):
            node.text = original
            remaining -= extra
    result = ET.tostring(root, encoding="unicode").replace("\r", "&#13;")
    return result if parse_summary(result, len(inputs)) is not None else None


__all__ = ["input_limit", "normalize_summary", "parse_summary"]
