"""Capture actual outbound requests, including Google GenAI's transport boundary."""

import json
from dataclasses import replace
from xml.etree import ElementTree as ET

import httpx
import httpx2
import pytest
from google.genai._api_client import BaseApiClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from agent.compaction import ContextCompactionError, build_supervisor_compactor
from agent.compaction.summary_xml import parse_summary
from agent.models.chat import load_chat_model
from agent.models.output_limits import summary_output_selection
from agent.models.summary_messages import project_summary
from schemas.config import Config, ContextCompactionConfig
from schemas.model_selection import ThinkingSettings
from tests.handoff_fixture import xml_reply
from tests.unit.test_context_compaction_integration import (
    SummaryResolver,
    request,
    selection,
)


@pytest.mark.parametrize(
    "provider,mode,limit",
    [
        ("OpenAI", "chat_completions", "max_completion_tokens"),
        ("OpenAI", "responses", "max_output_tokens"),
        ("OpenAI Compatible", "chat_completions", "max_completion_tokens"),
        ("OpenAI Compatible", "responses", "max_output_tokens"),
        ("Anthropic", "auto", "max_tokens"),
        ("Google", "auto", "maxOutputTokens"),
        ("DeepSeek", "auto", "max_tokens"),
    ],
)
@pytest.mark.parametrize("ending", ["tool", "assistant", "human"])
async def test_history_controls_on_wire(monkeypatch, provider, mode, limit, ending):
    captured = []

    class Captured(BaseException):
        pass

    async def send(self, request, **kwargs):
        captured.append(json.loads(request.content))
        raise Captured

    async def google_send(self, http_request, *args, **kwargs):
        captured.append(http_request.data)
        raise Captured

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr(BaseApiClient, "_async_request", google_send)
    model = selection(
        "gemini-2.5-flash" if provider == "Google" else "test-model",
        provider,
        api_mode=mode,
    )
    if provider == "DeepSeek" and ending == "tool":
        model = model.model_copy(
            update={"thinking": ThinkingSettings(type="deepseek", value="high")}
        )
    if provider == "Anthropic" and ending == "tool":
        model = model.model_copy(
            update={
                "thinking": ThinkingSettings(type="budget", value=1024, max_tokens=3000)
            }
        )
    client = load_chat_model(
        summary_output_selection(model, 1500),
        disable_streaming=True,
        max_retries=1 if provider == "Google" else 0,
    )
    history = [
        SystemMessage(content="<history_context_start>"),
        SystemMessage(content="<summary>OLDER</summary>"),
        HumanMessage(content="QUESTION"),
        AIMessage(
            content="CALL_NOTE",
            additional_kwargs={"reasoning_content": "THOUGHT"}
            if provider == "DeepSeek" and ending == "tool"
            else {},
            tool_calls=[
                dict(name="lookup", args={"page": n}, id=f"call_{n}") for n in (1, 2)
            ],
        ),
        ToolMessage(name="lookup", content="RESULT_A", tool_call_id="call_1"),
        ToolMessage(name="lookup", content="RESULT_B", tool_call_id="call_2"),
    ]
    if ending != "tool":
        history.append(AIMessage(content="ANSWER"))
    if ending == "human":
        history.append(HumanMessage(content="CORRECTION"))
    history.extend(
        [
            SystemMessage(content="<history_context_end>"),
            SystemMessage(content="FINAL_REMINDER"),
        ]
    )
    messages = project_summary(
        provider.lower(), SystemMessage(content="REFERENCE"), tuple(history)
    )
    with pytest.raises(Captured):
        await getattr(client, "_agenerate")(messages)
    (body,) = captured
    assert not body.get("tools") and "response_format" not in body
    if provider == "Google":
        assert body["generationConfig"][limit] == 1500
        front = json.dumps(body["systemInstruction"])
        turns = json.dumps(body["contents"])
        assert turns.count("functionResponse") == turns.count("functionCall") == 2
    else:
        assert body[limit] == 1500
        front = json.dumps(body.get("system", ""))
        turns = json.dumps(body.get("messages", body.get("input")))
        for n in (1, 2):
            assert turns.count(f"call_{n}") == 2
    if provider == "DeepSeek" and ending == "tool":
        assert body["thinking"]["type"] == "enabled" and "THOUGHT" in turns
    if provider == "Anthropic" and ending == "tool":
        assert body["thinking"]["budget_tokens"] == 1024
    wire = front + turns
    markers = [
        "REFERENCE",
        "history_context_start",
        "OLDER",
        "QUESTION",
        "CALL_NOTE",
        "RESULT_A",
        "RESULT_B",
    ]
    if ending != "tool":
        markers.append("ANSWER")
    if ending == "human":
        markers.append("CORRECTION")
    markers += ["history_context_end", "FINAL_REMINDER"]
    assert all(wire.count(m) == 1 for m in markers)
    assert [wire.index(m) for m in markers] == sorted(wire.index(m) for m in markers)
    assert "FINAL_REMINDER" in turns


async def test_active_turn_isolation_and_xml_repair(monkeypatch):
    raw = [
        HumanMessage(content="上海 <A> & B"),
        AIMessage(
            content="",
            tool_calls=[dict(name="query", args={"question": "更改？"}, id="q")],
        ),
        ToolMessage(content='{"free_text":"撤销 B"}', name="query", tool_call_id="q"),
        AIMessage(content="history" * 4500),
        HumanMessage(
            content=[
                {"type": "text", "text": "LATEST_TEXT"},
                {"type": "image_url", "image_url": {"url": "LATEST_IMAGE"}},
            ],
            additional_kwargs={
                "attachments": [
                    {"file_id": "LATEST_FILE", "original_filename": "LATEST_NAME"}
                ]
            },
        ),
        AIMessage(
            content="",
            tool_calls=[dict(name="lookup", args={"ref": "LATEST_REF"}, id="latest")],
        ),
        ToolMessage(content="LATEST_RESULT", name="lookup", tool_call_id="latest"),
    ]
    original = [m.model_dump() for m in raw]
    calls = []

    class Summary:
        async def ainvoke(self, messages, **kwargs):
            calls.append(messages)
            return AIMessage(
                content=xml_reply(messages, count=2).replace(
                    '<user_input index="2">input</user_input>',
                    '<user_input index="2" type="query"><answer>wrong</answer></user_input>',
                )
                if len(calls) == 2 and "LATEST_FILE" not in str(messages)
                else "invalid"
            )

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: Summary()
    )
    cfg = ContextCompactionConfig(
        model_context_windows={"small": 40000, "large": 80000}
    )
    pipeline = build_supervisor_compactor(
        Config(context_compaction=cfg),
        model_resolver=SummaryResolver(selection("large")),
    )
    req = replace(
        request(raw, model=selection("small", vision=True), settings=cfg),
        system_prompts=(SystemMessage(content="ACTUAL_AGENT"),),
    )
    assert pipeline is not None
    result = await pipeline.acompact(req)
    assert len(calls) == 2 and all(
        "LATEST_" not in str(batch) and "ACTUAL_AGENT" in batch[0].content
        for batch in calls
    )
    assert calls[0][1:] == calls[1][1:]
    assert result.model_messages[1:] == raw[4:]
    assert isinstance(result.model_messages[0], SystemMessage)
    snap = result.build_snapshot()
    assert (
        snap["source_message_count"] == 4
        and snap.get("user_input_count") == 2
        and snap.get("format_version") == 5
    )
    assert [
        n.findtext("answer") if len(n) else n.text
        for n in ET.fromstring(snap.get("summary", "")).findall(
            "user_history/user_input"
        )
    ] == ["上海 <A> & B", "撤销 B"]
    assert "LATEST_" not in snap.get("summary", "")
    assert [m.model_dump() for m in raw] == original
    calls.clear()
    with pytest.raises(ContextCompactionError, match="invalid_xml"):
        await pipeline.acompact(replace(req, manual=True))
    assert len(calls) == 2 and all("LATEST_FILE" in str(batch) for batch in calls)


def test_xml_rejects_nested_history_and_entities():
    valid = xml_reply([], count=2)
    assert parse_summary(valid, 2) is not None
    for broken in (
        valid.replace('index="2"', 'index="1"'),
        valid.replace("done", "<summary/>"),
        '<!DOCTYPE summary [<!ENTITY x "test">]>' + valid,
        valid.replace("user_history", "other"),
    ):
        assert parse_summary(broken, 2) is None


async def test_three_replacements_keep_all_six_corrections(monkeypatch):
    inputs = [
        "我想找上海或者杭州的 Python 岗位。",
        "最低 20k。",
        "杭州不要了。",
        "薪资改成 25k，前面的 20k 作废。",
        "不要帮我投递，只做比较。",
        "我没有 Kubernetes 生产经验，之前那条是你的建议。",
    ]
    cfg = ContextCompactionConfig(
        model_context_windows={"small": 40000, "large": 80000}
    )
    pipeline = build_supervisor_compactor(
        Config(context_compaction=cfg),
        model_resolver=SummaryResolver(selection("large")),
    )
    assert pipeline is not None
    prior = None
    batches = []

    class Summary:
        async def ainvoke(self, messages, **kwargs):
            batches.append(messages)
            if prior:
                assert sum(m.content == prior.get("summary") for m in messages) == 1
            return AIMessage(content=xml_reply(messages, "已确认最新约束"))

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: Summary()
    )
    raw = []
    for i in range(3):
        raw.extend([HumanMessage(content=t) for t in inputs[2 * i : 2 * i + 2]])
        raw.append(AIMessage(content="背景" * 5500))
        req = replace(request(raw, model=selection("small"), settings=cfg), manual=True)
        if prior:
            req.runtime.state["context_compaction"] = prior
        result = await pipeline.acompact(req)
        prior = result.build_snapshot()
        assert prior.get("revision") == i + 1 and prior["source_message_count"] == len(
            raw
        )
        assert len(result.model_messages) == 1 and isinstance(
            result.model_messages[0], SystemMessage
        )
        root = ET.fromstring(prior.get("summary", ""))
        assert [n.text for n in root.findall("user_history/user_input")] == inputs[
            : 2 * i + 2
        ]
    assert len(batches) == 3
