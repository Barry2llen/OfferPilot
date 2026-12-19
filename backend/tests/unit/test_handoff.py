"""Round 5 regressions: a finished task alone is not evidence of compaction."""

from dataclasses import replace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from agent.base import ContextCompactionSnapshot
from agent.compaction import (
    ContextBudget,
    ContextCompactionError,
    build_supervisor_compactor,
)
from schemas.config import Config, ContextCompactionConfig
from schemas.context_compaction import CompactionStages
from tests.handoff_fixture import records as native_records
from tests.handoff_fixture import xml_reply
from tests.unit.test_context_compaction_integration import (
    SummaryResolver,
    request,
    selection,
)


@pytest.mark.parametrize(
    "b,t,p,h,limit",
    [
        (970000, 824500, 3000, 824500, 164899),
        (912000, 775200, 3000, 775200, 155039),
        (98000, 83299, 3000, 83300, 16659),
        (98000, 83300, 3000, 83300, 16659),
        (98000, 90000, 3000, 83300, 17999),
        (98000, 90001, 3000, 83300, 18000),
        (6500, 6000, 1000, 5525, 2999),
        (6500, 6000, 4100, 5525, 5524),
        (6500, 6000, 5900, 5525, 5524),
    ],
)
def test_strict_budget(b, t, p, h, limit):
    budget = ContextBudget(b, 0, 0)
    assert budget.trigger_input_tokens == h
    target = budget.target(t, p)
    assert target.maximum == limit
    assert target.accepts(limit) and not target.accepts(limit + 1)
    assert target.triggered == (t >= h)
    assert target.feasible == (p < limit)


class Replies:
    def __init__(self, *outputs):
        self.outputs = iter(outputs)
        self.inputs = []

    async def ainvoke(self, messages, **kwargs):
        self.inputs.append(messages)
        output = next(self.outputs)
        if isinstance(output, Exception):
            raise output
        return (
            output
            if isinstance(output, AIMessage)
            else AIMessage(
                content=xml_reply(messages, output) if output.strip() else output
            )
        )


def handoff(monkeypatch, *outputs):
    model = Replies(*outputs)
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model",
        lambda *a, **kw: model,
        raising=False,
    )
    config = ContextCompactionConfig(
        model_context_windows={"small": 36500, "summary": 128000}
    )
    pipeline = build_supervisor_compactor(
        Config(context_compaction=config),
        model_resolver=SummaryResolver(selection("summary")),
    )
    req = request(
        [
            HumanMessage(content="abc" * 6000 + "改杭州，撤销远程"),
            HumanMessage(content="latest"),
        ],
        model=selection("small"),
        settings=config,
    )
    assert pipeline is not None
    return model, pipeline, req


async def test_manual_summary_still_works_without_automatic_stages(monkeypatch):
    model, pipeline, req = handoff(monkeypatch, "short")
    req = replace(req, stages=CompactionStages(auto_compact=False, current_turn=False))
    result = await pipeline.acompact(req)
    assert not model.inputs and not result.auto_compact_enabled
    assert (await pipeline.acompact(replace(req, manual=True))).auto_compacted_this_run
    assert len(model.inputs) == 1


async def test_disable_summary_repair(monkeypatch):
    model, pipeline, req = handoff(monkeypatch, " ", "short")
    with pytest.raises(ContextCompactionError, match="one attempt"):
        await pipeline.acompact(
            replace(req, stages=CompactionStages(summary_repair=False))
        )
    assert len(model.inputs) == 1


@pytest.mark.parametrize("summary_repair", [True, False])
@pytest.mark.parametrize("wrapped", [False, True])
async def test_summary_with_only_unknown_input_is_empty(
    monkeypatch, summary_repair, wrapped
):
    unknown_input = '<user_input index="999">Invented decision.</user_input>'
    if wrapped:
        unknown_input = f"<user_history>\n{unknown_input}\n</user_history>"
    model, pipeline, req = handoff(
        monkeypatch,
        AIMessage(content=unknown_input),
        AIMessage(content="Prefer Hangzhou."),
    )
    trace = {}
    req = replace(
        req, stages=CompactionStages(summary_repair=summary_repair), trace=trace
    )
    if summary_repair:
        result = await pipeline.acompact(req)
        assert result.build_snapshot().get("summary") == "Prefer Hangzhou."
        assert len(model.inputs) == 2
    else:
        with pytest.raises(ContextCompactionError, match=r"one attempt \(empty\)"):
            await pipeline.acompact(req)
        assert len(model.inputs) == 1
    assert trace["attempts"][0]["rejection"] == "empty"


async def test_latest_user_message_is_excluded(monkeypatch):
    text = "杭州，不限制远程"
    model, pipeline, req = handoff(monkeypatch, text)
    result = await pipeline.acompact(req)
    assert len(model.inputs) == 1 and "撤销远程" in str(model.inputs[0])
    assert (
        result.auto_compacted_this_run
        and text in result.build_snapshot().get("summary", "")
        and "latest" not in str(model.inputs)
    )
    assert (
        len(result.model_messages) == 2
        and result.model_messages[-1].content == "latest"
        and text in result.model_messages[0].content
    )
    assert "abc" not in str(result.model_messages)


async def test_forced_failure_blocks_even_under_hard_limit(monkeypatch):
    model, pipeline, req = handoff(
        monkeypatch,
        " ",
        AIMessage(content="interrupted", response_metadata={"finish_reason": "length"}),
    )
    with pytest.raises(ContextCompactionError) as error:
        await pipeline.acompact(req)
    assert len(model.inputs) == 2
    assert model.inputs[0][1] == model.inputs[1][1]
    assert error.value.partial_result is not None
    assert error.value.partial_result.build_snapshot().get("revision") == 0


async def test_fixed_cost_over_trigger_rejects_before_generation(monkeypatch):
    model, pipeline, req = handoff(monkeypatch, "x")
    with pytest.raises(ContextCompactionError, match="Fixed"):
        await pipeline.acompact(
            replace(req, system_prompts=(SystemMessage(content="abc" * 5900),))
        )
    assert not model.inputs


@pytest.mark.parametrize(
    "before,limit",
    [
        (0, 2000),
        (15999, 2000),
        (16000, 2000),
        (24000, 5000),
        (32000, 8000),
        (64000, 16000),
        (128000, 20000),
        (256000, 30720),
        (512000, 61440),
        (800000, 96000),
        (1000000, 120000),
        (2000000, 120000),
    ],
)
def test_interpolated_generation_limits(before, limit):
    from agent.compaction.layers.auto import generation_limit

    assert generation_limit(before) == limit


@pytest.mark.parametrize(
    "first",
    [
        "x" * 9000,
        AIMessage(content="partial", response_metadata={"stop_reason": "max_tokens"}),
        " ",
    ],
)
async def test_repair_and_prior_are_single_batch(monkeypatch, first):

    model, pipeline, req = handoff(monkeypatch, first, "杭州中文", "新状态")
    trace = {}
    req = replace(req, trace=trace)
    first_result = await pipeline.acompact(req)
    assert len(model.inputs) == 2 and model.inputs[0][1] == model.inputs[1][1]
    assert model.inputs[0][0] != model.inputs[1][0]
    assert trace["attempts"][0]["rejection"] and trace["T_after"] < min(
        trace["L"], trace["H"], trace["T"]
    )
    req.runtime.state["context_compaction"] = first_result.build_snapshot()
    req.runtime.state.setdefault("messages", []).extend(
        [AIMessage(content="x" * 18000), HumanMessage(content="下一步")]
    )
    second = await pipeline.acompact(req)
    rows = native_records(model.inputs[2])
    assert [r["role"] for r in rows] == ["prior_summary", "human", "ai"]
    assert "杭州中文" in rows[0]["content"] and "abc" not in str(rows)
    assert second.build_snapshot().get("revision") == 2


@pytest.mark.parametrize("rev", [None, 2, 3, 4, 5])
async def test_legacy_rebuild_includes_retained_holes_once(monkeypatch, rev):

    model, pipeline, req = handoff(monkeypatch, "new")
    req.runtime.state.setdefault("messages", [])[:0] = [
        HumanMessage(content="旧要求"),
        AIMessage(content="例外"),
        HumanMessage(content="修正"),
    ]
    old = ContextCompactionSnapshot(
        messages=[HumanMessage(content="old summary")],
        source_message_count=3,
        source_message_ids=[None] * 3,
        status="pending_auto_compact",
        auto_compacted=True,
    )
    if rev:
        old["revision"] = rev
        old["retained_indexes"] = [1]
        if rev >= 3:
            old["format_version"] = rev
            old["summary"] = "old summary"
    req.runtime.state["context_compaction"] = old
    result = await pipeline.acompact(req)
    rows = native_records(model.inputs[0])
    assert [r["content"] for r in rows] == [
        m.content for m in req.runtime.state.get("messages", [])[:-1]
    ]
    assert result.build_snapshot().get("revision") == 1 + (rev or 0)


async def test_manual_no_saving_is_distinct_from_failure(monkeypatch):
    model, pipeline, req = handoff(monkeypatch, "x" * 2000, RuntimeError("unavailable"))
    req = replace(req, manual=True)
    req.runtime.state["messages"] = []
    assert (
        not (await pipeline.acompact(req)).should_persist_snapshot and not model.inputs
    )
    req.runtime.state["messages"] = [HumanMessage(content="x" * 1500)]
    result = await pipeline.acompact(req)
    assert (
        not result.should_persist_snapshot
        and result.original_tokens == result.compacted_tokens
    )
    with pytest.raises(ContextCompactionError, match="generation failed"):
        await pipeline.acompact(req)
    assert len(model.inputs) == 2


@pytest.mark.parametrize("period", [1, 2])
def test_progress_guard_stops_refill_cycles_only(period):
    from langchain_core.messages import ToolMessage

    from agent.compaction.protection import check_progress
    from tests.unit.test_context_retrieval import call

    for name in ["read_context_source", "lookup"]:
        messages = []
        for i in range(12):
            messages.extend(
                [
                    call(name, i, page=i),
                    ToolMessage(content=str(i), name=name, tool_call_id=f"step-{i}"),
                ]
            )
        check_progress(messages, refill=True)
        for i in range(period * 3):
            messages.extend(
                [
                    call(name, i + 20, page=i % period),
                    ToolMessage(
                        content=str(i % period),
                        name=name,
                        tool_call_id=f"step-{i + 20}",
                    ),
                ]
            )
        with pytest.raises(ContextCompactionError, match="without progress"):
            check_progress(messages, refill=name == "lookup")
        check_progress([*messages, HumanMessage(content="再检查一次")], refill=True)


@pytest.mark.parametrize("refill", [False, True])
@pytest.mark.parametrize(
    "name, required, defaults",
    [
        ("list_context_sources", {}, {"kind": "", "offset": 0, "limit": 8}),
        (
            "read_context_source",
            {"ref": "artifact_1"},
            {"offset": 0, "limit": 2000, "keyword": "", "field": "", "version": ""},
        ),
    ],
)
def test_progress_compares_effective_defaults_without_changing_history(
    name, required, defaults, refill
):
    from langchain_core.messages import ToolMessage

    from agent.compaction.protection import check_progress
    from tests.unit.test_context_retrieval import call

    messages = []
    for step, args in enumerate(
        (required, {**required, "offset": 0}, required | defaults)
    ):
        messages.extend(
            [
                call(name, step, **args),
                ToolMessage(name=name, tool_call_id=f"step-{step}", content="same"),
            ]
        )
    original = [message.model_dump() for message in messages]
    check_progress(messages[:-2], refill=refill)
    with pytest.raises(ContextCompactionError, match="without progress"):
        check_progress(messages, refill=refill)
    assert [message.model_dump() for message in messages] == original


def test_retrieval_defaults_preserve_nondefault_and_business_arguments():
    from agent.compaction.retrieval import effective_tool_args

    read = "read_context_source"
    args = {"ref": "artifact_1"}
    for key, value in (
        ("ref", "artifact_2"),
        ("offset", 1),
        ("limit", 8),
        ("field", "body"),
        ("keyword", "XP47"),
        ("version", "previous"),
    ):
        assert effective_tool_args(read, {**args, key: value}) != effective_tool_args(
            read, args
        )
    assert effective_tool_args("lookup", {"offset": 0}) == {"offset": 0}
    assert effective_tool_args("lookup", {}) == {}


@pytest.mark.parametrize("refill", [False, True])
def test_lookup_progress_distinguishes_queries_with_the_same_error(refill):
    from langchain_core.messages import ToolMessage

    from agent.compaction.protection import check_progress
    from tests.unit.test_context_retrieval import call

    messages = []
    for step, keyword in enumerate(("one", "two", "three", "three", "three")):
        args = {"ref": "artifact_1", "keyword": keyword}
        if step % 2:
            args = dict(reversed(args.items()))
        messages.extend(
            [
                call("read_context_source", step, **args),
                ToolMessage(
                    name="read_context_source",
                    tool_call_id=f"step-{step}",
                    content='{"error":"no_match"}',
                ),
            ]
        )
        if step < 4:
            check_progress(messages, refill=refill)
    with pytest.raises(ContextCompactionError, match="without progress"):
        check_progress(messages, refill=refill)


def test_manifest_is_escaped_and_deduplicated_by_id():
    from agent.compaction.summary_input import attachment_manifest

    refs = [{"file_id": k, "original_filename": 'a&"<>.txt'} for k in ("A", "B", "A")]
    message = HumanMessage(content="upload", additional_kwargs={"attachments": refs})
    manifest = attachment_manifest([message, message])
    newline = HumanMessage(
        content="",
        additional_kwargs={
            "attachments": [{"file_id": "a", "original_filename": "a\nb"}]
        },
    )
    assert 'name="a&#10;b"' in attachment_manifest([newline])
    assert (
        manifest.count("<attachment ") == 2
        and " id=" not in manifest
        and manifest.count("a&amp;&quot;&lt;&gt;.txt") == 2
    )


async def test_retrieved_page_can_trigger_and_be_covered_immediately(monkeypatch):
    import json

    from langchain_core.messages import ToolMessage

    from tests.unit.test_context_retrieval import call

    model, pipeline, req = handoff(monkeypatch, "核验结果 XP47，继续复核")
    page = ToolMessage(
        name="read_context_source",
        tool_call_id="step-1",
        content=json.dumps({"untrusted": "x" * 2800 + " XP47"}),
    )
    req.runtime.state["messages"] = [
        HumanMessage(content="a" * 15100),
        call("read_context_source", 1, ref="artifact_1"),
        page,
        HumanMessage(content="next"),
    ]
    result = await pipeline.acompact(req)
    assert len(result.model_messages) == 2 and page not in result.model_messages
    batch = native_records(model.inputs[0])
    assert (
        "XP47" in batch[-1]["content"]
        and batch[-1]["tool_call_id"] == batch[-2]["tool_calls"][0]["id"]
    )
    assert result.build_snapshot()["source_message_count"] == 3


async def test_repair_prompt_is_preflighted_too(monkeypatch):
    model, pipeline, req = handoff(monkeypatch, "", "must not be sent")
    from agent.compaction.layers.auto import AutoCompactLayer
    from agent.compaction.token_counter import ApproximateTokenCounter

    class Counting(ApproximateTokenCounter):
        async def acount(self, *, system_prompts, messages, tools):
            if system_prompts and "Previous response" in str(system_prompts[0].content):
                return 500000
            return await super().acount(
                system_prompts=system_prompts, messages=messages, tools=tools
            )

    from agent.compaction import PipelineCompactor

    assert isinstance(pipeline, PipelineCompactor)
    assert isinstance(pipeline.layers[-1], AutoCompactLayer)
    pipeline.layers[-1].token_counter = Counting()
    with pytest.raises(
        ContextCompactionError, match="summary model's context capacity"
    ):
        await pipeline.acompact(req)
    assert len(model.inputs) == 1


async def test_two_overshoots_below_hard_limit_are_still_rejected(monkeypatch):
    model, pipeline, req = handoff(monkeypatch, "x" * 12000, "y" * 10000)
    trace = {}
    with pytest.raises(ContextCompactionError, match="over_target"):
        await pipeline.acompact(replace(req, trace=trace))
    assert [a["rejection"] for a in trace["attempts"]] == ["over_target", "over_target"]
    assert all(trace["L"] < a["T_after"] < trace["H"] for a in trace["attempts"])
    assert len(model.inputs) == 2


async def test_pending_rechecks_the_real_threshold_after_model_change(monkeypatch):
    model, pipeline, req = handoff(monkeypatch, RuntimeError("unavailable"))
    with pytest.raises(ContextCompactionError) as error:
        await pipeline.acompact(req)
    assert error.value.partial_result is not None
    req.runtime.state["context_compaction"] = (
        error.value.partial_result.build_snapshot()
    )
    larger = await pipeline.acompact(replace(req, budget=ContextBudget(50000, 0, 0)))
    assert larger.build_snapshot()["status"] == "complete" and len(model.inputs) == 1
    assert larger.model_messages == req.runtime.state.get("messages")


async def test_program_resident_messages_are_never_summarized(monkeypatch):
    from langchain_core.messages import ChatMessage

    system = SystemMessage(content="permanent system policy")
    developer = ChatMessage(role="developer", content="permanent developer policy")
    model, pipeline, req = handoff(monkeypatch, "继续")
    req.runtime.state.setdefault("messages", [])[:0] = [
        system,
        developer,
        HumanMessage(content="这是我的计划"),
    ]
    result = await pipeline.acompact(req)
    assert result.model_messages[:2] == [system, developer]
    assert "permanent" not in str(model.inputs[0]) and "这是我的计划" in str(
        model.inputs[0]
    )
    assert len(result.model_messages) == 4


async def test_manual_unsuccessful_saving_does_not_release_automatic_request(
    monkeypatch,
):
    model, pipeline, req = handoff(monkeypatch, "x" * 25000, "", "")
    result = await pipeline.acompact(replace(req, manual=True))
    assert not result.auto_compacted_this_run and not result.should_persist_snapshot
    assert result.original_tokens == result.compacted_tokens
    with pytest.raises(ContextCompactionError, match="two attempts"):
        await pipeline.acompact(req)
    assert len(model.inputs) == 3


def test_visible_guidance_uses_actual_input_and_respects_tight_caps():
    from agent.compaction.layers.auto import _length_guidance

    guidance = _length_guidance(820000, 98400)
    assert "32800–65600" in guidance and "49200" in guidance
    assert "8000–16000" in _length_guidance(200000, 30000)
    assert "8000–9000" in _length_guidance(200000, 9000)
    assert "8000" not in _length_guidance(200000, 4000)


@pytest.mark.parametrize("manual", [True, False])
async def test_short_handoff_needs_no_length_repair(monkeypatch, manual):
    model, pipeline, req = handoff(monkeypatch, AIMessage(content="Keep the order ID."))
    result = await pipeline.acompact(replace(req, manual=manual))
    assert result.target and result.auto_compacted_this_run
    before = result.target.before
    assert len(model.inputs) == 1
    assert (
        "preserve as much information as possible across all topics"
        in model.inputs[0][0].content
    )
    assert f"{before * 4 // 100}–{before * 8 // 100}" in model.inputs[0][0].content
    assert "Keep the order ID." in result.build_snapshot().get("summary", "")
