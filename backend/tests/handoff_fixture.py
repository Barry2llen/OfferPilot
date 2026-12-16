"""Deterministic XML replies and inspection of native handoff messages."""

import json
import re
from xml.etree import ElementTree as ET

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage


def xml_reply(messages, text="done", *, count=None):
    if count is None:
        match = re.search(r"Total indexed inputs: (\d+)", messages[0].content)
        assert match
        count = int(match[1])
    root = ET.Element("summary")
    for name in "goal user_history requirements context decisions attachments progress blockers continuation".split():
        node = ET.SubElement(root, name)
        if name == "user_history":
            for i in range(count):
                ET.SubElement(node, "user_input", index=str(i + 1)).text = "input"
        elif name != "attachments":
            node.text = text if name == "context" else "-"
    return ET.tostring(root, encoding="unicode")


def records(messages):
    rows = []
    if "<history_context_start>" in messages[0].content:
        previous = messages[0].content.split("<history_context_start>")[-1].strip()
        if previous:
            rows.append({"role": "prior_summary", "content": previous})
        assert "<history_context_end>" in messages[-1].content
        history = messages[1:-1]
        if tail := messages[-1].content.split("<history_context_end>")[0]:
            history.append(HumanMessage(content=tail.removesuffix("\n")))
    else:
        assert messages[1].content == "<history_context_start>"
        assert messages[-2].content == "<history_context_end>"
        history = messages[2:-2]
    for m in history:
        content = (
            m.content.split("\n[user_input index=")[0]
            .split("\n[sources ")[0]
            .split("\n[call ")[0]
        )
        row = {
            "role": "prior_summary" if isinstance(m, SystemMessage) else m.type,
            "content": content,
        }
        if isinstance(m, HumanMessage) and "\n[attachments " in content:
            row["content"], data = content.split("\n[attachments ", 1)
            row["attachments"] = json.loads(data[:-1])
        if isinstance(m, AIMessage):
            row["tool_calls"] = m.tool_calls
        if isinstance(m, ToolMessage):
            row.update(name=m.name, tool_call_id=m.tool_call_id)
        rows.append(row)
    return rows
