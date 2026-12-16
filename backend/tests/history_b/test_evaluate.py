"""Offline tests for the paid replay's wire, resume and evidence accounting."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    message_to_dict,
)

from tests.history_b import evaluate
from tests.history_b.assemble import save
from tests.history_b.results import inspect_result


def _trial(tmp_path):
    t = object.__new__(evaluate.Trial)
    t.data = {"hops": [{}], "calls": [], "sha256": "frozen"}
    t.path = tmp_path / "trial.json"
    t.start = 0
    t.task = "核对原始岗位。"
    t.cached = []
    return t


async def test_low_and_paired_tool_exchange(tmp_path):
    t = _trial(tmp_path)
    create = AsyncMock(
        return_value=SimpleNamespace(
            output_text="答复",
            output=[],
            status="completed",
            model="gpt-6-luna",
            usage=SimpleNamespace(model_dump=lambda: {"input_tokens": 23}),
        )
    )
    t.api = SimpleNamespace(responses=SimpleNamespace(create=create))
    items = [
        AIMessage(
            content="",
            tool_calls=[dict(name="web_search", id="c", args={"query": "杭州"})],
        ),
        ToolMessage(
            content="岗位资料", tool_call_id="c", artifact={"hidden": "private"}
        ),
        HumanMessage(content=t.task),
    ]
    await t.infer(items, [], "main", 20000)
    body = create.call_args.kwargs
    assert (
        body["model"] == "gpt-6-luna"
        and body["reasoning"] == {"effort": "low"}
        and body["store"] is False
    )
    assert body["input"][0]["call_id"] == body["input"][1]["call_id"] == "c"
    assert "private" not in str(body)
    with pytest.raises(AssertionError):
        await t.infer(items, [], "summary", 4096)
    with pytest.raises(AssertionError):
        await t.infer(items + [HumanMessage(content=t.task)], [], "main", 512)
    assert create.await_count == 1


async def test_resume_preserves_parallel_tool_calls(tmp_path):
    t = _trial(tmp_path)
    old = dict(
        sha256="frozen",
        seconds=1,
        calls=[
            dict(
                kind="main",
                text="",
                limit=222,
                finish="stop",
                usage={"input_tokens_details": {"cached_tokens": 8}},
            ),
            {"kind": "followup", "error": "RateLimitError"},
        ],
        reads=[
            dict(name="read_context_source", id=f"c{i}", args={"ref": str(i)}, hop=0)
            for i in range(2)
        ],
    )
    t.resume(old)
    msg, u, _ = await t.infer([HumanMessage(content=t.task)], [], "main", 222)
    assert [c.id for c in msg.tool_calls] == ["c0", "c1"]
    assert (
        t.data["replayed"] == 1
        and not t.cached
        and u.input_tokens_details.cached_tokens == 8
    )


def test_evidence_needs_original_page(tmp_path):
    folder = tmp_path / "sets" / "64k"
    folder.mkdir(parents=True)
    save(folder / "expected.json", {"job": {"code": "GR-4"}})
    text = (
        "GR-4 公司招聘 技术岗位"
        + "某项具体要求。" * 14
        + "税前月薪 12–19k，每周远程2天。"
    )
    msg = ToolMessage(
        name="analyze_job_description",
        tool_call_id="jd",
        content="",
        artifact={"detail": {"raw_text": text}},
    )
    (folder / "messages.jsonl").write_text(
        json.dumps(message_to_dict(msg)), encoding="utf8"
    )
    r: dict = dict(
        size=64,
        rep=11,
        hops=[{"trace": {}}],
        complete=True,
        answer="答案",
        calls=[],
        reads=[],
    )
    for sample, expected in [("查GR-4薪资和远程", False), (text, True)]:
        r["reads"] = [
            dict(name="read_context_source", page=json.dumps({"untrusted": sample}))
        ]
        assert inspect_result(tmp_path, "summary", r)["verified"] is expected
