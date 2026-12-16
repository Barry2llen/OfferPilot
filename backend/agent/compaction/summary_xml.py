"""Validate generated history before accepting or restoring a handoff."""

import re
from collections.abc import Sequence
from html import escape
from xml.etree import ElementTree as ET

from langchain_core.messages import BaseMessage

from .summary_input import is_input, user_text

_SECTIONS = {
    "goal",
    "user_history",
    "requirements",
    "context",
    "decisions",
    "attachment_notes",
    "progress",
    "blockers",
    "continuation",
}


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
    ):
        return None
    if (
        len(list(root.iter("summary"))) != 1
        or len(list(root.iter("user_history"))) != 1
    ):
        return None
    history = root.find("user_history")
    if (
        history is None
        or (history.text or "").strip()
        or len(history) != count
        or len(list(root.iter("user_input"))) != count
    ):
        return None
    for i, node in enumerate(history, 1):
        if (
            node.tag != "user_input"
            or node.attrib != {"index": str(i)}
            or (node.tail or "").strip()
            or len(node)
            or not (node.text or "").strip()
        ):
            return None
    # Bound serialization depth even for adversarial model output.
    if root.find("./*/*/*/*/*/*") is not None:
        return None
    return root


def normalize_summary(
    text: str, prefix: Sequence[BaseMessage], allowance: int
) -> str | None:
    inputs = [m for m in prefix if is_input(m)]
    root = parse_summary(text, len(inputs))
    if root is None:
        return None
    # Prefer exact wording where the shared history budget permits it.
    nodes = root.findall("user_history/user_input")
    remaining = max(0, allowance * 3 - len(text.encode()))
    for m, node in zip(inputs, nodes, strict=True):
        original = user_text(m)
        if not original.strip() or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", original):
            continue
        extra = len(escape(original, quote=False).encode()) - len(
            escape(node.text or "", quote=False).encode()
        )
        if extra <= 0 or (
            len(original.encode()) <= allowance * 3 // max(2, len(inputs))
            and extra <= remaining
        ):
            node.text = original
            remaining -= extra
    return ET.tostring(root, encoding="unicode").replace("\r", "&#13;")
