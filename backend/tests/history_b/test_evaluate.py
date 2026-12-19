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
    t.data = {
        "hops": [{}],
        "calls": [],
        "sha256": "frozen",
        "complete": False,
        "reads": [],
    }
    t.steps = evaluate.DEFAULT_STEPS
    t.path = tmp_path / "trial.json"
    t.start = 0
    t.task = "核对原始岗位。"
    t.cached = []
    return t


@pytest.mark.parametrize("effort", ["low", "medium", "xhigh"])
async def test_effort_and_paired_tool_exchange(tmp_path, effort):
    t = _trial(tmp_path)
    t.data["effort"] = effort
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
        and body["reasoning"] == {"effort": effort}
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


async def test_ab_offline_wire_capacity_is_separate_from_live(tmp_path, monkeypatch):
    class Encoding:
        def encode_ordinary(self, value):
            return range(len(value))

    monkeypatch.setattr(evaluate, "_encoding", Encoding)
    trial = _trial(tmp_path)
    trial.data.update(mode="B-auto", offline=True)
    create = AsyncMock()
    trial.api = SimpleNamespace(responses=SimpleNamespace(create=create))
    payload = [HumanMessage(content="full-body")]
    msg, _, _ = await trial.infer(payload, [], "summary", 2000)
    assert "<decision>" in msg.content and trial.data["calls"][0]["simulated"]
    monkeypatch.setattr(evaluate, "REPLAY_INPUT_LIMIT", 1)
    with pytest.raises(evaluate.ContextCompactionError, match="exceeds"):
        await trial.infer(payload, [], "summary", 2000)
    assert trial.data["capacity_exceeded"] == "summary"
    create.assert_not_awaited()


@pytest.mark.parametrize("effort", ["medium", "xhigh"])
async def test_provider_count_blocks_before_generation(tmp_path, monkeypatch, effort):
    t = _trial(tmp_path)
    t.data.update(mode="B-auto", offline=False, effort=effort)
    monkeypatch.setattr(evaluate, "_wire_tokens", lambda *args: 923328)
    create = AsyncMock()
    count = AsyncMock(return_value=SimpleNamespace(input_tokens=923152))
    t.api = SimpleNamespace(
        responses=SimpleNamespace(
            create=create, input_tokens=SimpleNamespace(count=count)
        )
    )
    with pytest.raises(evaluate.ContextCompactionError, match="923152"):
        await t.infer([HumanMessage(content="payload")], [], "summary", 20000)
    assert t.data["calls"][0]["provider_count"] == 923152
    assert count.call_args.kwargs["reasoning"] == {"effort": effort}
    create.assert_not_awaited()


def test_step_metrics_count_main_turns_and_report_late_answers(tmp_path):
    from tests.history_b.results import step_report

    assert evaluate.DEFAULT_STEPS == 100
    t = _trial(tmp_path)
    t.data.update(
        mode="B-manual",
        effort="medium",
        window_folder="1000k-luna",
        offline=False,
        complete=True,
        calls=[dict(kind="summary", usage={}, retries=2), dict(kind="main", usage={})]
        + [dict(kind="followup", usage={}) for _ in range(12)],
        reads=[dict(hop=0), dict(hop=0)],
    )
    t.record()
    saved = json.loads(t.path.read_text("utf8"))
    assert saved["steps_used"] == saved["answer_step"] == 13
    assert saved["tool_calls"] == saved["retries"] == 2
    assert saved["summary_calls"] == 1 and saved["step_limit"] == 100
    t.path = tmp_path / "timeout.json"
    t.data.update(complete=False, error="hop_limit")
    t.data["calls"].extend(dict(kind="followup", usage={}) for _ in range(87))
    t.record()
    assert t.data["answer_step"] is None and t.data["steps_used"] == 100
    row = next(r for r in step_report(tmp_path) if r["window"] == "1000k-luna")
    assert row["step_exhaustions"] == 1 and row["answered_by_12"] == 0
    assert row["median_answer_step"] == 13 and row["mean_steps"] == 56.5


def test_step_metrics_exclude_failed_requests():
    data = dict(
        complete=False,
        reads=[],
        calls=[
            dict(kind="main", usage={}),
            dict(kind="followup", retries=3, error="RateLimitError"),
        ],
    )
    metrics = evaluate.step_metrics(data, 20)
    assert metrics["steps_used"] == 1 and metrics["step_limit"] == 20
    assert metrics["answer_step"] is None and metrics["retries"] == 3
