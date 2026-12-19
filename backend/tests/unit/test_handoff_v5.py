"""Selective history, trusted query binding and isolated replay."""

import json
from dataclasses import replace
from xml.etree import ElementTree as ET

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent.compaction.pipeline import build_supervisor_compactor
from agent.compaction.summary_input import HANDOFF_PROMPT, attachment_manifest
from agent.compaction.summary_xml import input_limit, normalize_summary, query_history
from schemas.config import Config, ContextCompactionConfig
from schemas.model_selection import ThinkingSettings
from schemas.query import QueryRequest
from tests.handoff_fixture import xml_reply
from tests.history_b import evaluate
from tests.unit.test_context_compaction_integration import SummaryResolver, selection
from tests.unit.test_handoff import handoff


def _summary(*indexes: int) -> str:
    root = ET.fromstring(xml_reply([], count=0))
    history = root.find("user_history")
    assert history is not None
    for i in indexes:
        node = ET.SubElement(history, "user_input", index=str(abs(i)))
        if i < 0:
            node.set("type", "query")
            ET.SubElement(node, "answer").text = "invented"
        else:
            node.text = "brief"
    return ET.tostring(root, encoding="unicode")


def test_limits_and_origin_recovery():
    assert [
        input_limit(n)
        for n in (1999, 2000, 3999, 4000, 7999, 8000, 15999, 16000, 31999, 32000)
    ] == [12, 20, 20, 32, 32, 48, 48, 64, 64, 80]
    raw = [HumanMessage(content=f"{i}<a>&\r") for i in range(1, 14)]
    selected = normalize_summary(_summary(3, 1, 1, 14, 2), raw, 1999)
    assert [
        n.get("index")
        for n in ET.fromstring(selected).findall("user_history/user_input")
    ] == ["1", "2", "3"]
    limited = normalize_summary(_summary(*range(1, 14)), raw, 1999)
    assert len(ET.fromstring(limited).findall("user_history/user_input")) == 12
    out = normalize_summary(_summary(1, 13), raw, 1999)
    assert out
    assert [n.text for n in ET.fromstring(out).findall("user_history/user_input")] == [
        raw[0].content,
        raw[-1].content,
    ]


def test_query_binding_multiple_parallel_answers():
    options = [
        dict(id=str(i), label=label) for i, label in enumerate(("A&B", "<B>", "no"))
    ]
    calls = [
        dict(id=k, name="query", args=dict(question=k + "?", options=options))
        for k in ("first", "second", "error", "pending")
    ]
    raw = [
        AIMessage(content="", tool_calls=calls),
        ToolMessage(
            content=json.dumps(
                dict(selected_options=options[:2], free_text="extra", note="memo")
            ),
            tool_call_id="second",
            name="query",
            artifact={"question": "hidden"},
        ),
        ToolMessage(
            content=json.dumps(dict(selected_options=options[:1])),
            tool_call_id="first",
            name="query",
        ),
        ToolMessage(
            content="failed", tool_call_id="error", status="error", name="query"
        ),
    ]
    out = normalize_summary(_summary(-1, -2), raw, 2000)
    assert out and "invented" not in out and "hidden" not in out
    first, second = ET.fromstring(out).findall("user_history/user_input")
    assert [(n.tag, n.text) for n in first] == [
        ("question", "second?"),
        ("selection", "A&B"),
        ("selection", "<B>"),
        ("free_text", "extra"),
        ("note", "memo"),
    ]
    assert [n.text for n in second] == ["first?", "A&B"]
    for idx in (1, -3, -4):
        assert normalize_summary(_summary(idx), raw, 2000) == out
    assert "invented" not in normalize_summary(_summary(-1), raw[1:], 2000)


@pytest.mark.parametrize("has_artifact", [True, False])
def test_query_binding_preserves_normalized_option_text(has_artifact):
    args = {
        "question": " Where should we look? ",
        "selection_mode": "multiple",
        "options": [
            {"id": " shanghai ", "label": "Shanghai ", "description": "First"},
            {"id": "beijing", "label": "Beijing", "description": "Second"},
        ],
    }
    request = QueryRequest.model_validate(args)
    option = request.options[0]
    call = AIMessage(content="", tool_calls=[dict(id="city", name="query", args=args)])
    result = ToolMessage(
        name="query",
        tool_call_id="city",
        content=json.dumps(
            {
                "selected_options": [{"id": option.id, "label": option.label}],
                "free_text": "Also search nearby cities",
                "note": "Remote only",
            }
        ),
        artifact=request.model_dump(exclude={"type"}) if has_artifact else None,
    )
    raw = [HumanMessage(content="Find jobs"), call, result]
    records = query_history(raw)
    record = ET.fromstring(records).find("user_input")
    assert record is not None and record.attrib == {"index": "2", "type": "query"}
    assert [(node.tag, node.text) for node in record] == [
        ("question", "Where should we look?"),
        ("selection", "Shanghai"),
        ("free_text", "Also search nearby cities"),
        ("note", "Remote only"),
    ]
    assert normalize_summary("Keep looking.", raw, 2000) == records + "Keep looking."
    assert query_history([result]) == ""


def test_attachment_identity_and_missing_note():
    refs = [dict(file_id=f, original_filename="same&.md") for f in ("v1", "v2", "v1")]
    raw = [HumanMessage(content="file", additional_kwargs={"attachments": refs})]
    assert attachment_manifest(raw).count('<attachment name="same&amp;.md"/>') == 2
    assert '<attachment name="filename">' in HANDOFF_PROMPT
    assert "free-text summary" in HANDOFF_PROMPT
    text = """<attachment name="same&amp;.md">latest</attachment>
The user withdrew the earlier payment claim. A & B remain pending."""
    assert normalize_summary(text, raw, 2000) == text


@pytest.mark.parametrize(
    "prior",
    [
        "只保留自然语言摘要，下一步继续核对。",
        "<attachment name='简历.md'>第一版\n\n下一步确认变更 & 撤销项。",
        '<user_input index="888">unknown</user_input>\n<goal>继续',
        '<!DOCTYPE summary [<!ENTITY x "test">]><summary>&x;</summary>',
    ],
)
async def test_free_form_snapshot_restores_without_format_retry(monkeypatch, prior):
    model, pipeline, req = handoff(
        monkeypatch, AIMessage(content=prior), AIMessage(content="继续处理新的限制")
    )
    trace = {}
    first = (await pipeline.acompact(replace(req, trace=trace))).build_snapshot()
    assert first.get("summary") and len(trace["attempts"]) == 1
    if "888" not in prior:
        assert first.get("summary") == prior
    req.runtime.state["context_compaction"] = json.loads(json.dumps(first))
    req.runtime.state.setdefault("messages", []).extend(
        [AIMessage(content="x" * 21000), HumanMessage(content="new")]
    )
    second = (await pipeline.acompact(req)).build_snapshot()
    assert second.get("summary") == "继续处理新的限制"
    assert (
        len(model.inputs) == 2
        and sum(m.content == first.get("summary") for m in model.inputs[1]) == 1
    )


async def test_sparse_snapshot_reselection(monkeypatch):
    model, pipeline, req = handoff(
        monkeypatch,
        AIMessage(content=_summary(2)),
        AIMessage(content=_summary(1, 4) + "\n继续。"),
    )
    messages = req.runtime.state.setdefault("messages", [])
    messages.insert(1, HumanMessage(content="old preference"))
    first = (await pipeline.acompact(req)).build_snapshot()
    assert first.get("user_input_count", "") == 2
    req.runtime.state["context_compaction"] = json.loads(json.dumps(first))
    messages.extend(
        [
            HumanMessage(content="changed"),
            AIMessage(content="x" * 21000),
            HumanMessage(content="new"),
        ]
    )
    trace = {}
    second = (await pipeline.acompact(replace(req, trace=trace))).build_snapshot()
    assert len(trace["attempts"]) == 1 and "abc" not in second.get("summary", "")
    assert second.get("user_input_count", "") == 4 and second.get("revision", "") == 2
    assert "changed" in second.get(
        "summary", ""
    ) and "old preference" not in second.get("summary", "")
    assert sum(m.content == first.get("summary", "") for m in model.inputs[-1]) == 1
    markers = [
        line
        for message in model.inputs[-1]
        if isinstance(message, HumanMessage)
        for line in str(message.content).splitlines()
        if line.startswith("<user_input ")
    ]
    assert markers == ['<user_input index="3"/>', '<user_input index="4"/>']
    assert '<user_input index="4">changed</user_input>' in normalize_summary(
        markers[-1], messages, 4000
    )


async def test_isolated_native_payload_and_active_turn(monkeypatch):
    class Encoding:
        def encode_ordinary(self, wire):
            return range(len(wire) // 3)

    monkeypatch.setattr(evaluate, "_encoding", Encoding)
    model, _, req = handoff(monkeypatch, AIMessage(content=_summary()))

    def forbidden(*args):
        pytest.fail("current turn reduction")

    monkeypatch.setattr("agent.compaction.layers.auto.shrink_turn", forbidden)
    body = "attachment-body" * 900
    result = "full-result" * 1700
    raw = [
        HumanMessage(
            content=[dict(type="text", text=body)],
            additional_kwargs={
                "attachments": [dict(file_id="f", original_filename="test.md")],
                "display_content": "prompt",
            },
        ),
        AIMessage(content="", tool_calls=[dict(name="search", id="a", args={})]),
        ToolMessage(
            content=result,
            name="search",
            tool_call_id="a",
            artifact={"secret": "private"},
        ),
        HumanMessage(content="latest"),
        AIMessage(content="", tool_calls=[dict(name="search", id="b", args={})]),
        ToolMessage(content="CURRENT_TURN_RESULT", name="search", tool_call_id="b"),
    ]
    req.runtime.state["messages"] = raw
    a = await evaluate.ab_pipeline("A").acompact(replace(req, estimate_only=True))
    b = await evaluate.ab_pipeline("B").acompact(req)
    assert list(a.model_messages) == raw and not a.applied_layers
    assert list(b.model_messages[1:]) == raw[3:] and b.applied_layers == (
        "auto_compact",
    )
    for messages in (a.model_messages, model.inputs[0]):
        wire = str(evaluate._items(messages))
        assert body in wire and result in wire and "private" not in wire
    assert "latest" not in str(model.inputs[0]) and "CURRENT_TURN_RESULT" not in str(
        model.inputs[0]
    )
    assert '<attachment name="test.md"/>' in model.inputs[0][0].content


@pytest.mark.parametrize(
    "effort,cap", [("medium", None), ("none", None), ("medium", 9000)]
)
async def test_reasoning_room_does_not_expand_main_target(monkeypatch, effort, cap):
    replies, _, req = handoff(monkeypatch, "done")
    model = selection("summary")
    model.thinking = ThinkingSettings(type="effort", value=effort)
    settings = ContextCompactionConfig(
        model_context_windows={"summary": 128000}, summary_token_cap=cap
    )
    pipeline = build_supervisor_compactor(
        Config(context_compaction=settings), model_resolver=SummaryResolver(model)
    )
    assert pipeline
    req.runtime.state["messages"] = [
        AIMessage(content="x" * 192000),
        HumanMessage(content="latest"),
    ]
    trace = {}
    result = await pipeline.acompact(
        replace(
            req,
            budget=replace(req.budget, max_context_tokens=94000, capacity=None),
            trace=trace,
        )
    )
    attempt = trace["attempts"][0]
    assert result.target and result.target.accepts(result.compacted_tokens)
    room = result.target.maximum - result.target.fixed
    expected = cap or (room if effort == "none" else trace["generation_limit"])
    assert attempt["limit"] == expected
    assert attempt["visible_limit"] == min(room, expected)
    assert (
        f"visible handoff within {min(room, expected)} tokens"
        in replies.inputs[0][0].content
    )
    assert trace["generation_limit"] >= 16000 > room
