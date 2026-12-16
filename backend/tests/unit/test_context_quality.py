import json
from dataclasses import replace
from time import perf_counter
from unittest.mock import patch

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from langchain_core.utils.function_calling import convert_to_openai_tool

from agent.compaction import ApproximateTokenCounter, build_supervisor_compactor
from agent.compaction.index import RegistryCache
from agent.compaction.retrieval import context_tools
from schemas.config import Config, ContextCompactionConfig
from tests.context_trace import EXPECTED, SYSTEM, score, stage
from tests.flash_eval import FLASH, LUNA, Meter
from tests.handoff_fixture import xml_reply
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
        async def ainvoke(self, messages, **kwargs):
            return AIMessage(content=xml_reply(messages, "Continue"))

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **kw: Stub()
    )
    cfg = ContextCompactionConfig(
        summary_token_cap=2200,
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


@pytest.mark.parametrize("scenario", ["resume", "booking"])
async def test_paid_harness_uses_only_synthetic_stub_offline(
    temporary_database_manager,
    temporary_async_database_manager,
    monkeypatch,
    tmp_path,
    scenario,
):
    from types import SimpleNamespace

    from tests import flash_eval
    from tests.context_trace import score_research

    monkeypatch.setenv("OFFER_EVAL", "flash")
    monkeypatch.setenv("OFFER_EVAL_SCENARIO", scenario)
    monkeypatch.setattr(
        flash_eval, "dotenv_values", lambda *a, **kw: {"DEEPSEEK_API_KEY": "dummy"}
    )
    monkeypatch.chdir(tmp_path)
    (tmp_path / "dev").mkdir()

    async def generate(self, messages, tools, kind, limit):
        if kind == "summary":
            assert not tools and "<summary>" in messages[0].content
            self.calls.append({"finish_reason": "stop", "input": 1000, "output": 50})
            return AIMessage(content=xml_reply(messages, "交接"))
        assert tools and "交接" in str(messages)
        self.calls.append({"kind": kind})
        return SimpleNamespace(content="{}", tool_calls=[])

    monkeypatch.setattr(Meter, "generate", generate)
    await flash_eval.test_trace(
        "pressure",
        temporary_database_manager,
        temporary_async_database_manager,
        monkeypatch,
    )
    report = json.loads(
        (tmp_path / "dev/handoff-results.jsonl").read_text(encoding="utf8")
    )
    assert report["accepted"] == report["continued"] == 3 and report["completed"] == 0
    assert all(
        item["generations"] == 1
        and item["T_after"] < min(item["L"], item["H"], item["T"])
        and not item["task_complete"]
        for item in report["triggers"]
    )
    assert score_research(
        2, json.dumps(dict(room="新厅", seats=26, ticket="Q77", next="签到草稿"))
    )["complete"]
