"""Round 4. Use real request preparation and database checkpoints with local LLMs."""

import asyncio
import json
from dataclasses import replace
from time import perf_counter

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

from agent.agents.supervisor.agent import SupervisorAgent
from agent.checkpointers import DatabaseCheckpointer
from agent.compaction import (
    ApproximateTokenCounter,
    ContextCompactionError,
    build_supervisor_compactor,
)
from agent.compaction.index import RegistryCache
from agent.compaction.memory import MINIMUM_MEMORY, TaskMemory
from agent.compaction.retrieval import context_tools
from agent.compaction.sources import SourceRegistry
from agent.compaction.views import read_snapshot
from schemas.config import Config, ContextCompactionConfig
from tests.unit.test_context_compaction_integration import (
    SummaryResolver,
    request,
    selection,
)
from tests.unit.test_database_checkpointer import make_checkpoint, make_config


def assert_same(left, right):
    assert left.sources == right.sources
    assert left.prefixes == right.prefixes
    assert left.user_files == right.user_files
    assert left.files == right.files
    assert left.by_message == right.by_message
    assert left.origins == right.origins


def test_append_and_mutation(temporary_database_manager):
    db = temporary_database_manager
    cache = RegistryCache(db, capacity=1)
    raw = [
        HumanMessage(content="one", id="1"),
        AIMessage(
            content="two",
            id="2",
            tool_calls=[dict(name="lookup", args={"inputs": [1]}, id="c")],
        ),
        ToolMessage(
            content="three", name="lookup", tool_call_id="c", artifact={"nested": ["a"]}
        ),
        HumanMessage(content="end", id="same"),
    ]
    for n in range(1, len(raw) + 1):
        assert_same(cache.build("a", raw[:n]), SourceRegistry(db, "a", raw[:n]))
    first = cache.build("a", raw)
    assert (cache.stats.full, cache.stats.incremental, cache.stats.hits) == (1, 3, 1)

    def verify():
        nonlocal first
        new = cache.build("a", raw)
        assert new.prefixes[-1] != first.prefixes[-1]
        assert_same(new, SourceRegistry(db, "a", raw))
        first = new

    raw[1].tool_calls[0]["args"]["inputs"][0] = True
    verify()
    raw[2].artifact["nested"][0] = "b"
    verify()
    raw[2].content = "changed"
    verify()
    raw[2].status = "error"
    verify()
    raw[2].artifact["nested"][0] = "ignored by retrieval"
    verify()
    raw[0].additional_kwargs["display_content"] = "edited"
    verify()
    raw[0] = AIMessage(content="one", id="1")
    verify()
    raw[0], raw[1] = raw[1], raw[0]
    verify()
    del raw[1]
    verify()
    assert cache.stats.full == 10
    other = cache.build("b", raw)
    assert not other.sources.keys() & first.sources.keys()
    cache.build("a", raw)
    assert cache.stats.full == 12
    tiny = RegistryCache(db, max_bytes=1)
    for _ in range(2):
        tiny.build("a", raw)
    assert tiny.stats.full == 2


def test_index_measurement(temporary_database_manager):
    raw = [HumanMessage(content="start")]
    for i in range(16):
        raw.extend(
            [
                AIMessage(
                    content="",
                    tool_calls=[dict(name="lookup", args={"page": i}, id=str(i))],
                ),
                ToolMessage(
                    content="A" * 12000,
                    name="lookup",
                    tool_call_id=str(i),
                    artifact={"body": "B" * 12000},
                ),
            ]
        )
    cache = RegistryCache(temporary_database_manager)
    millis = total = processed = 0
    for end in range(3, len(raw) + 1, 2):
        start = perf_counter()
        full = SourceRegistry(temporary_database_manager, "bench", raw[:end])
        millis += (perf_counter() - start) * 1000
        total += full.indexed_bytes
        processed += end
        assert_same(cache.build("bench", raw[:end]), full)
    assert cache.stats.full == 1 and cache.stats.incremental == 15
    assert (
        cache.stats.messages == len(raw)
        and cache.stats.payload_bytes == full.indexed_bytes
    )
    print("INDEX_METRICS", processed, total, round(millis, 2), cache.stats)


@pytest.mark.parametrize("keep", [0, 1, 2])
def test_dispositions_cover_every_constraint(temporary_database_manager, keep):
    raw = [
        HumanMessage(content="上海"),
        HumanMessage(content="全职"),
        HumanMessage(content=["两项均撤销", "取消全职", "都保留"][keep]),
    ]
    reg = SourceRegistry(temporary_database_manager, "migration", raw)
    refs = [reg.refs(i)[0] for i in range(3)]
    records = [
        dict(role="prior_summary", legacy_constraints=["上海", "全职"], allowed_refs=[])
    ]
    records.extend(
        dict(role="human", recovered=i < 2, allowed_refs=[r])
        for i, r in enumerate(refs)
    )
    history = HumanMessage(content=json.dumps(records))
    active = [
        dict(text=raw[i].content, origin="user", refs=[refs[i]], supersedes=[])
        for i in range(keep)
    ]
    dispositions = [
        dict(
            index=i,
            disposition="kept" if i < keep else "revoked",
            target=i if i < keep else -1,
            refs=[refs[i]] if i < keep else [refs[i], refs[2]],
        )
        for i in range(2)
    ]

    def check(rows):
        result = TaskMemory.model_validate(
            {
                **MINIMUM_MEMORY.model_dump(),
                "active_constraints": active,
                "migration": rows,
            }
        )
        result.check(reg, history, 1500)
        return result

    assert len(check(dispositions).active_constraints) == keep
    for bad in [
        dispositions[:1],
        dispositions[:1] * 2,
        [dispositions[0], {**dispositions[1], "refs": ["user_fake"]}],
        [
            dispositions[0],
            dict(index=1, disposition="revoked", target=-1, refs=[refs[1]]),
        ],
    ]:
        with pytest.raises(ValueError):
            check(bad)


def settings():
    return ContextCompactionConfig(
        keep_recent_turns=0,
        reserved_output_tokens=500,
        safety_margin_tokens=500,
        summary_max_tokens=1500,
        model_context_windows={"small": 6000, "large": 30000, "summary": 45000},
    )


class Summary:
    def __init__(self):
        self.calls = 0
        self.cancel = False
        self.fail = False

    async def ainvoke(self, messages, *, max_repair_attempts):
        assert max_repair_attempts == 0
        self.calls += 1
        if self.cancel:
            raise asyncio.CancelledError()
        if self.fail:
            raise RuntimeError("unavailable")
        records = json.loads(messages[1].content)
        refs = [
            r for row in records for r in row["allowed_refs"] if r.startswith("user_")
        ]
        return MINIMUM_MEMORY.model_copy(
            update={"goal": "original", "resource_refs": refs[:2]}
        )


async def test_idless_coverage_pending_and_fork(
    temporary_database_manager, monkeypatch
):
    summary = Summary()
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **k: summary
    )
    cfg = settings()
    pipeline = build_supervisor_compactor(
        Config(context_compaction=cfg),
        model_resolver=SummaryResolver(selection("summary")),
    )
    raw = [
        HumanMessage(content="old"),
        SystemMessage(content="policy"),
        AIMessage(content="x" * 19000),
        HumanMessage(content="current"),
    ]

    def prepare(messages, sidecar=None, thread="a", model="small"):
        reg = SourceRegistry(temporary_database_manager, thread, messages)
        req = request(messages, model=selection(model), settings=cfg)
        if sidecar:
            req.runtime.state["context_compaction"] = sidecar
        return replace(req, tools=tuple(context_tools(reg)))

    result = await pipeline.acompact(prepare(raw))
    saved = result.build_snapshot()
    assert saved["source_message_count"] == 3 and saved["retained_indexes"] == [1]
    assert saved["revision"] == 1 and list(saved["evidence"].values()) == [0]
    assert len(saved["messages"]) == 1
    restored = await pipeline.acompact(prepare(raw, saved, model="large"))
    assert restored.build_snapshot() == saved
    assert [[r.index for r in e.sources] for e in restored.entries] == [
        [1],
        [0, 2],
        [3],
    ]
    for messages, thread in [
        (raw, "b"),
        (raw[:2], "a"),
        ([HumanMessage(content="edited"), *raw[1:]], "a"),
        (raw[:2] + raw[3:], "a"),
    ]:
        rebuilt = await pipeline.acompact(prepare(messages, saved, thread, "large"))
        assert rebuilt.model_messages == messages
        assert not rebuilt.build_snapshot()["auto_compacted"]
    summary.fail = True
    longer = raw + [AIMessage(content="z" * 20000), HumanMessage(content="next")]
    with pytest.raises(ContextCompactionError) as error:
        await pipeline.acompact(prepare(longer, saved))
    pending = error.value.partial_result.build_snapshot()
    assert pending == {**saved, "status": "pending_auto_compact"}
    summary.fail = False
    resumed = await pipeline.acompact(prepare(longer, pending))
    assert resumed.build_snapshot()["revision"] == 2
    assert resumed.build_snapshot()["source_message_count"] == 5
    print(
        "MEMORY_METRICS",
        saved["revision"],
        result.original_tokens,
        result.compacted_tokens,
        resumed.build_snapshot()["revision"],
        resumed.original_tokens,
        resumed.compacted_tokens,
    )


async def test_supervisor_restart_and_cancel(
    temporary_database_manager, temporary_async_database_manager, monkeypatch
):
    db = temporary_database_manager
    db.initialize_tables()
    summary = Summary()
    seen = []

    @tool
    def detail(query: str) -> str:
        """Inspect selected details."""
        return query

    class Model:
        def bind_tools(self, tools):
            self.tools = tools
            return self

        async def ainvoke(self, messages):
            seen.append((messages, self.tools))
            return AIMessage(content="ok")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **k: summary
    )

    def restart(tools):
        return SupervisorAgent(
            checkpointer=DatabaseCheckpointer(db, temporary_async_database_manager),
            config=Config(context_compaction=settings()),
            context_database=db,
            tools=tools,
            compaction_model_resolver=SummaryResolver(selection("summary")),
        ).get_agent()

    config = make_config("restart")
    first = await restart([]).ainvoke(
        {
            "model": selection("small"),
            "messages": [
                HumanMessage(content="first", id="first"),
                AIMessage(content="x" * 20000),
                HumanMessage(content="now"),
            ],
        },
        config,
        durability="sync",
    )
    saved = first["context_compaction"]
    graph = restart([detail])
    second = await graph.ainvoke(
        {"model": selection("large"), "messages": [HumanMessage(content="next")]},
        config,
        durability="sync",
    )
    assert summary.calls == 1 and second["context_compaction"] == saved
    assert "small" in seen[0][0][0].content and "large" in seen[1][0][0].content
    assert len(seen[1][1]) == len(seen[0][1]) + 1
    assert saved["messages"][0] in seen[1][0]
    assert (
        await ApproximateTokenCounter().acount(
            system_prompts=(), messages=seen[1][0], tools=seen[1][1]
        )
        < 29000
    )
    summary.cancel = True
    with pytest.raises(asyncio.CancelledError):
        await graph.ainvoke(
            {
                "model": selection("small"),
                "messages": [
                    AIMessage(content="z" * 18000),
                    HumanMessage(content="later"),
                ],
            },
            config,
            durability="sync",
        )
    restored = await restart([]).aget_state(config)
    assert restored.values["context_compaction"] == saved
    assert summary.calls == 2 and len(seen) == 2
    assert restored.values["messages"][-1].content == "later"
    assert "prepared_model_call" not in restored.values
    registry = SourceRegistry(db, "restart", restored.values["messages"])
    assert (
        read_snapshot(restored.values, restored.values["messages"], registry) == saved
    )


async def test_late_checkpoint_rejected(
    temporary_database_manager, temporary_async_database_manager
):
    db = temporary_database_manager
    db.initialize_tables()
    saver = DatabaseCheckpointer(db, temporary_async_database_manager)

    def checkpoint(key, revision):
        cp = make_checkpoint(key, message=key, version=key)
        cp["channel_values"]["context_compaction"] = {"revision": revision}
        cp["channel_versions"]["context_compaction"] = key
        return cp

    initial = checkpoint("01", 1)
    config = make_config("race")
    base = saver.put(
        config, initial, {"source": "input", "step": -1}, initial["channel_versions"]
    )
    winner = checkpoint("02", 2)
    await saver.aput(
        base, winner, {"source": "loop", "step": 0}, winner["channel_versions"]
    )
    assert await saver.is_superseded("race", "01")
    stale = checkpoint("03", 2)
    with pytest.raises(RuntimeError, match="Stale"):
        await saver.aput(
            base, stale, {"source": "loop", "step": 0}, stale["channel_versions"]
        )
    with pytest.raises(RuntimeError, match="Stale"):
        saver.put(base, stale, {"source": "loop", "step": 0}, stale["channel_versions"])
    assert saver.get_tuple(config).checkpoint == winner
    assert [item.checkpoint["id"] async for item in saver.alist(config)] == ["02", "01"]


async def test_late_generation_never_reports_success(
    temporary_database_manager, temporary_async_database_manager, monkeypatch
):
    db = temporary_database_manager
    db.initialize_tables()
    saver = DatabaseCheckpointer(db, temporary_async_database_manager)
    started = asyncio.Event()
    release = asyncio.Event()
    events = []
    calls = []

    class Delayed:
        async def ainvoke(self, messages, *, max_repair_attempts):
            first = not started.is_set()
            if first:
                started.set()
                await release.wait()
            return MINIMUM_MEMORY.model_copy(update={"goal": "old" if first else "new"})

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            calls.append(messages)
            return AIMessage(content="ok")

    async def notify(name, data):
        if name == "on_context_compaction":
            events.append(data["phase"])

    async def stop(request):
        raise RuntimeError(request["message"])

    monkeypatch.setattr("agent.graphs.model_call.ask_user", stop)
    monkeypatch.setattr("agent.graphs.model_call.adispatch_custom_event_safely", notify)
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **k: Delayed()
    )
    graph = SupervisorAgent(
        checkpointer=saver,
        config=Config(context_compaction=settings()),
        context_database=db,
        compaction_model_resolver=SummaryResolver(selection("summary")),
    ).get_agent()
    config = make_config("slow")
    old = asyncio.create_task(
        graph.ainvoke(
            {
                "model": selection("small"),
                "messages": [
                    HumanMessage(content="first"),
                    AIMessage(content="x" * 20000),
                    HumanMessage(content="now"),
                ],
            },
            config,
            durability="sync",
        )
    )
    try:
        await asyncio.wait_for(started.wait(), 10)
        winner = await graph.ainvoke(
            {"messages": [HumanMessage(content="latest")]}, config, durability="sync"
        )
    finally:
        release.set()
    with pytest.raises(RuntimeError, match="Context changed"):
        await old
    assert events == ["completed", "failed"] and len(calls) == 1
    restored = (await graph.aget_state(config)).values
    assert restored["context_compaction"] == winner["context_compaction"]
    assert '"goal":"new"' in restored["context_compaction"]["messages"][0].content


async def test_early_v2_and_corrupted_coverage(temporary_database_manager):
    from agent.compaction.summary_input import SUMMARY_ENVELOPE

    raw = [
        HumanMessage(content="old"),
        AIMessage(content="detail"),
        HumanMessage(content="current"),
    ]
    reg = SourceRegistry(temporary_database_manager, "early", raw)
    ref = reg.refs(0)[0]
    data = MINIMUM_MEMORY.model_dump()
    data["active_constraints"] = [
        dict(text="old", origin="user", refs=[ref], supersedes=[ref])
    ]
    legacy = SystemMessage(content=SUMMARY_ENVELOPE + json.dumps(data))
    cfg = settings()
    req = replace(
        request(raw, model=selection("large"), settings=cfg),
        tools=tuple(context_tools(reg)),
    )
    req.runtime.state["context_compaction"] = {
        "messages": [legacy, raw[1]],
        "source_message_count": 2,
        "source_message_ids": [None, None],
        "status": "complete",
        "auto_compacted": True,
        "history_digest": reg.legacy_digest(raw[:2]),
    }
    pipeline = build_supervisor_compactor(Config(context_compaction=cfg))
    result = await pipeline.acompact(req)
    saved = result.build_snapshot()
    assert saved["source_message_count"] == 1 and saved["evidence"] == {ref: 0}
    assert result.entries[1].sources[0].index == 1
    item = TaskMemory.model_validate_json(
        saved["messages"][0].content.removeprefix(SUMMARY_ENVELOPE)
    ).active_constraints[0]
    assert item.constraint_id == item.derived_id() and item.supersedes == []
    for change in [
        {"retained_indexes": [0]},
        {"versions": {ref: "wrong"}},
        {"evidence": {ref: 1}},
        {"revision": 3},
    ]:
        assert (
            read_snapshot({"context_compaction": {**saved, **change}}, raw, reg) is None
        )


@pytest.mark.parametrize("outcome", ["revoked", "incomplete", "updated"])
async def test_legacy_migration_single_request(
    outcome, temporary_database_manager, monkeypatch
):
    from agent.compaction.summary_input import SUMMARY_ENVELOPE
    from tests.unit.test_context_compaction_integration import summary

    old = summary().model_copy(update={"key_context_and_constraints": ["上海", "全职"]})
    message = HumanMessage(
        content=SUMMARY_ENVELOPE + old.model_dump_json(),
        additional_kwargs={"_offerpilot_context_compaction": "summary"},
    )
    raw = [
        HumanMessage(content="只看上海"),
        HumanMessage(content="只看全职"),
        HumanMessage(
            content="改成北京，全职要求待确认"
            if outcome == "updated"
            else "两条限制都撤销"
        ),
        AIMessage(content="x" * 11400),
        HumanMessage(content="继续"),
    ]
    reg = SourceRegistry(temporary_database_manager, "old", raw)
    saved = {
        "messages": [message],
        "source_message_count": 2,
        "source_message_ids": [None, None],
        "status": "complete",
        "auto_compacted": True,
    }
    inputs = []

    class Migrate:
        async def ainvoke(self, messages, *, max_repair_attempts):
            assert max_repair_attempts == 0
            rows = json.loads(messages[1].content)
            inputs.append(rows)
            assert rows[0]["legacy_constraints"] == ["上海", "全职"]
            assert [row["content"] for row in rows if row.get("recovered")] == [
                "只看上海",
                "只看全职",
            ]
            a, b, c = [reg.refs(i)[0] for i in range(3)]
            data = MINIMUM_MEMORY.model_dump()
            if outcome == "updated":
                data["active_constraints"] = [
                    dict(text="北京", origin="user", refs=[c], supersedes=[])
                ]
                data["open_tasks"] = [
                    dict(
                        text="确认全职要求", origin="uncertain", refs=[c], supersedes=[]
                    )
                ]
                data["migration"] = [
                    dict(index=0, disposition="replaced", target=0, refs=[a, c]),
                    dict(index=1, disposition="unconfirmed", target=0, refs=[b, c]),
                ]
            else:
                data["migration"] = [
                    dict(index=i, disposition="revoked", target=-1, refs=[ref, c])
                    for i, ref in enumerate([a, b])
                ]
                if outcome == "incomplete":
                    data["migration"].pop()
            return TaskMemory.model_validate(data)

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **k: Migrate()
    )
    cfg = settings()
    req = replace(
        request(raw, model=selection("small"), settings=cfg),
        tools=tuple(context_tools(reg)),
    )
    req.runtime.state["context_compaction"] = saved
    pipeline = build_supervisor_compactor(
        Config(context_compaction=cfg),
        model_resolver=SummaryResolver(selection("summary")),
    )
    result = await pipeline.acompact(req)
    current = result.build_snapshot()
    assert req.runtime.state["context_compaction"] == saved
    assert (
        req.budget.trigger_input_tokens
        <= result.original_tokens
        <= req.budget.available_input_tokens
    )
    if outcome == "incomplete":
        assert len(inputs) == 2 and inputs[0] == inputs[1]
        assert any(w.startswith("soft_degraded") for w in result.warnings)
        assert current["revision"] == 0 and current["source_message_count"] == 2
        assert result.model_messages == [message, *raw[2:]]
    else:
        assert len(inputs) == 1 and current["revision"] == 1
        assert current["source_message_count"] == 4
        assert current["evidence"] == {reg.refs(i)[0]: i for i in range(3)}
        memory = TaskMemory.model_validate_json(
            current["messages"][0].content.removeprefix(SUMMARY_ENVELOPE)
        )
        assert len(memory.migration) == 2
        if outcome == "updated":
            assert memory.active_constraints[0].text == "北京"
            assert memory.open_tasks[0].origin == "uncertain"
        else:
            assert memory.active_constraints == []


def test_capacity_error_recommends_larger_summary_model():
    from utils.i18n import public_run_error

    error = "Context compaction failed: The summary input exceeds the summary model's context capacity for fake/small"
    assert "容量更大的摘要模型" in public_run_error(error, "zh-CN")
    assert "larger input capacity" in public_run_error(error, "en-US")


def test_explicit_revocations_require_new_user_evidence(temporary_database_manager):
    raw = [
        HumanMessage(content="上海，全职"),
        HumanMessage(content="补充信息"),
        AIMessage(content="建议取消限制"),
        HumanMessage(content="取消两项限制"),
    ]
    reg = SourceRegistry(temporary_database_manager, "revocations", raw)
    source, old, suggestion, later = [reg.refs(i)[0] for i in range(4)]
    prior = TaskMemory.model_validate(
        {
            **MINIMUM_MEMORY.model_dump(),
            "active_constraints": [
                dict(text=t, origin="user", refs=[source], supersedes=[])
                for t in ("上海", "全职")
            ],
        }
    )
    history = HumanMessage(
        content=json.dumps(
            [
                dict(
                    role="prior_summary",
                    allowed_refs=[source, old],
                    prior_constraints=prior.model_dump()["active_constraints"],
                ),
                dict(role="tool", name="read_context_source", allowed_refs=[old]),
                dict(role="ai", allowed_refs=[suggestion]),
                dict(role="human", allowed_refs=[later]),
            ]
        )
    )
    city, job = prior.active_constraints

    def revoke(items, refs):
        result = TaskMemory.model_validate(
            {
                **MINIMUM_MEMORY.model_dump(),
                "active_constraints": items,
                "revoked_constraints": [
                    dict(constraint_id=c.constraint_id, ref=r) for c, r in refs
                ],
            }
        )
        result.check(reg, history, 1500)
        return result

    assert revoke([], [(city, later), (job, later)]).references() == {later}
    assert revoke([city], [(job, later)]).active_constraints == [city]
    for bad in (old, suggestion, source):
        with pytest.raises(ValueError, match="later user evidence"):
            revoke([city], [(job, bad)])
    for bad_rows in ([(city, later)], [(job, later), (job, later)]):
        with pytest.raises(ValueError, match="conflicting"):
            revoke([city], bad_rows)


@pytest.mark.parametrize("invalid", ["bad", -2, True])
async def test_corrupt_revision_can_recompact_immediately(
    temporary_database_manager, temporary_async_database_manager, monkeypatch, invalid
):
    db = temporary_database_manager
    db.initialize_tables()
    summary = Summary()

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return AIMessage(content="ok")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_structured_model", lambda *a, **k: summary
    )
    graph = SupervisorAgent(
        checkpointer=DatabaseCheckpointer(db, temporary_async_database_manager),
        config=Config(context_compaction=settings()),
        context_database=db,
        compaction_model_resolver=SummaryResolver(selection("summary")),
    ).get_agent()
    config = make_config("corrupt")
    initial = await graph.ainvoke(
        {
            "model": selection("small"),
            "messages": [
                HumanMessage(content="first"),
                AIMessage(content="x" * 20000),
                HumanMessage(content="now"),
            ],
        },
        config,
        durability="sync",
    )
    saved = initial["context_compaction"]
    assert saved["revision"] == 1
    await graph.aupdate_state(
        config,
        {"context_compaction": {**saved, "revision": invalid}},
        as_node="model_call",
    )
    result = await graph.ainvoke(
        {"messages": [HumanMessage(content="next")]}, config, durability="sync"
    )
    recovered = result["context_compaction"]
    assert summary.calls == 2 and recovered["revision"] == 1
    assert recovered["source_message_count"] > saved["source_message_count"]
    assert (await graph.aget_state(config)).values["context_compaction"] == recovered
