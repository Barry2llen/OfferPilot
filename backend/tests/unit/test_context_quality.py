import json
from dataclasses import replace
from time import perf_counter
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from agent.compaction import ApproximateTokenCounter, build_supervisor_compactor
from agent.compaction.index import RegistryCache
from agent.compaction.memory import MINIMUM_MEMORY, Constraint, TaskMemory
from agent.compaction.retrieval import context_tools
from agent.compaction.summary_input import SUMMARY_ENVELOPE
from schemas.config import Config, ContextCompactionConfig
from tests.context_trace import EXPECTED, SYSTEM, score, stage
from tests.flash_eval import FLASH, LUNA, Meter
from tests.unit.test_context_compaction_integration import (
    SummaryResolver,
    request,
    selection,
)


@pytest.mark.parametrize(
    "model,ledger,requests,cap",
    [(FLASH, "flash", 60, 3_000_000), (LUNA, "luna", 30, 120_000)],
)
async def test_limits_precede_network(
    tmp_path, monkeypatch, model, ledger, requests, cap
):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "dev").mkdir()
    path = tmp_path / "dev" / f"{ledger}-budget.json"
    meter = Meter({})
    meter.model = model
    for reserved in ([0] * requests, [cap - 1]):
        path.write_text(json.dumps(reserved))
        with pytest.raises(RuntimeError, match="budget exhausted"):
            await meter.generate([HumanMessage(content="test")], [], "summary", 512)
        assert json.loads(path.read_text()) == reserved


@pytest.mark.parametrize("index", range(3))
def test_scoring(index):
    expected = EXPECTED[index]

    def grade(answer):
        return score(index, json.dumps(answer), queried=True, verified=True)

    assert grade(expected)["complete"]
    assert not grade({**expected, "pages": True})["complete"]
    assert not grade({})["complete"]
    assert grade({**expected, "gain": "99%", "skill": "Rust"})["unsupported"] == 2
    if index:
        assert grade(EXPECTED[0])["stale"] == 3
    if index == 2:
        guessed = score(index, json.dumps(expected), queried=False, verified=False)
        assert not guessed["complete"] and not guessed["accurate"]


async def test_repeat_preparation(temporary_database_manager, monkeypatch):
    """Replay identical messages. Measure preparation, excluding generation and indexing."""

    class Stub:
        async def ainvoke(self, messages, *, max_repair_attempts):
            assert max_repair_attempts == 0
            return MINIMUM_MEMORY

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **kw: Stub()
    )
    cfg = ContextCompactionConfig(
        keep_recent_turns=0,
        summary_max_tokens=2200,
        model_context_windows={"small": 36500, "summary": 128000},
    )

    class UncachedCounter(ApproximateTokenCounter):
        """Custom counters keep the pre-optimization path using live tools."""

    cache = RegistryCache(temporary_database_manager)
    timings = {True: [], False: []}
    for cached in (False, True, True, False) * 3:
        compactor = build_supervisor_compactor(
            Config(context_compaction=cfg),
            token_counter=ApproximateTokenCounter() if cached else UncachedCounter(),
            model_resolver=SummaryResolver(selection("summary")),
        )
        assert compactor
        raw = []
        saved = None
        elapsed = 0
        with patch(
            "agent.compaction.token_counter.convert_to_openai_tool",
            wraps=convert_to_openai_tool,
        ) as convert:
            for i in range(3):
                raw.extend(stage(i))
                tools = tuple(context_tools(cache.build("trace", raw)))
                req = replace(
                    request(raw, model=selection("small"), settings=cfg),
                    tools=tools,
                    system_prompts=(SystemMessage(content=SYSTEM),),
                )
                if saved:
                    req.runtime.state["context_compaction"] = saved
                start = perf_counter()
                result = await compactor.acompact(req)
                elapsed += perf_counter() - start
                saved = result.build_snapshot()
                assert saved.get("revision") == i + 1
                assert (
                    result.compacted_tokens
                    == await ApproximateTokenCounter().acount(
                        system_prompts=req.system_prompts,
                        messages=result.model_messages,
                        tools=[convert_to_openai_tool(t) for t in tools],
                    )
                )
                raw.append(AIMessage(content=json.dumps(EXPECTED[i])))
        timings[cached].append(round(elapsed * 1000, 2))
        if cached:
            assert convert.call_count == 6
        else:
            assert convert.call_count > 6
            print("LIVE_CONVERSIONS", convert.call_count)
    print("PREP_MS", timings)


async def test_revocation_repair_reuses_history(
    temporary_database_manager, monkeypatch
):
    history = []

    class Summary:
        async def ainvoke(self, messages, *, max_repair_attempts):
            assert max_repair_attempts == 0
            prompt, records = messages
            history.append(records.content)
            assert '"supersedes":[]' in prompt.content
            if len(history) == 1:
                return TaskMemory.model_validate(
                    {
                        **MINIMUM_MEMORY.model_dump(),
                        "revoked_constraints": [
                            {"constraint_id": "made-up", "refs": ["invalid"]}
                        ],
                    }
                )
            assert "singular ref" in prompt.content
            return MINIMUM_MEMORY

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **kw: Summary()
    )
    cfg = ContextCompactionConfig(
        keep_recent_turns=0, model_context_windows={"small": 36500}
    )
    pipeline = build_supervisor_compactor(
        Config(context_compaction=cfg),
        model_resolver=SummaryResolver(selection("summary")),
    )
    assert pipeline
    raw = stage(0)
    tools = context_tools(
        RegistryCache(temporary_database_manager).build("repair", raw)
    )
    req = request(raw, model=selection("small"), settings=cfg)
    result = await pipeline.acompact(replace(req, tools=tuple(tools)))
    assert result.auto_compacted_this_run
    assert len(history) == 2 and history[0] == history[1]


async def test_eight_revisions_with_replacement_and_revocation(
    temporary_database_manager, monkeypatch
):
    """Script candidate dispositions. Verify the durable evidence and the next input."""

    class Script:
        async def ainvoke(self, messages, *, max_repair_attempts):
            records = json.loads(messages[1].content)
            prior = MINIMUM_MEMORY
            if records[0]["role"] == "prior_summary":
                assert 'Return "migration":[]' in messages[0].content
                assert "For each legacy_constraints" not in messages[0].content
                prior = TaskMemory.model_validate_json(
                    records[0]["content"].removeprefix(SUMMARY_ENVELOPE)
                )
            row = next(
                r
                for r in records
                if r["role"] == "human" and r["content"].startswith("要求")
            )
            ref = row["allowed_refs"][0]

            def constraint(text, old=None):
                return Constraint(
                    text=text,
                    origin="user",
                    refs=[ref],
                    supersedes=[old.constraint_id] if old else [],
                )

            items = list(prior.active_constraints)
            revoked = []
            if "上海" in row["content"]:
                items = [constraint(t) for t in ["中文", "上海", "远程"]]
            elif "杭州" in row["content"]:
                items[1] = constraint("杭州", items[1])
            elif "撤销" in row["content"]:
                revoked = [dict(constraint_id=items.pop().constraint_id, ref=ref)]
            return TaskMemory.model_validate(
                {
                    **MINIMUM_MEMORY.model_dump(),
                    "active_constraints": items,
                    "revoked_constraints": revoked,
                }
            )

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **kw: Script()
    )
    cfg = ContextCompactionConfig(
        keep_recent_turns=0, model_context_windows={"small": 36500}
    )
    pipeline = build_supervisor_compactor(
        Config(context_compaction=cfg),
        model_resolver=SummaryResolver(selection("summary")),
    )
    assert pipeline
    raw = []
    saved = None
    for i in range(8):
        update = {0: "中文，上海，远程", 2: "改投杭州", 4: "撤销远程"}.get(i, "不变")
        raw.extend(
            [
                HumanMessage(content="要求：" + update),
                AIMessage(content="建议投北京，未经确认。" + "旧版岗位资料" * 1200),
                HumanMessage(content="继续"),
            ]
        )
        reg = RegistryCache(temporary_database_manager).build("drift", raw)
        req = request(raw, model=selection("small"), settings=cfg)
        if saved:
            req.runtime.state["context_compaction"] = saved
        result = await pipeline.acompact(replace(req, tools=tuple(context_tools(reg))))
        saved = result.build_snapshot()
        assert saved.get("revision") == i + 1
        memory = TaskMemory.model_validate_json(
            str(saved["messages"][0].content).removeprefix(SUMMARY_ENVELOPE)
        )
        assert [c.text for c in memory.active_constraints] == [
            "中文",
            "上海" if i < 2 else "杭州",
        ] + (["远程"] if i < 4 else [])
        assert memory.active_constraints[0].refs == reg.refs(0)
        assert memory.active_constraints[1].refs == reg.refs(0 if i < 2 else 6)
        assert bool(memory.revoked_constraints) == (i == 4)
