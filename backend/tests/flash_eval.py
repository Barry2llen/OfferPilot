"""Explicit opt-in only. Run from backend with python -m pytest tests/flash_eval.py."""

import json
import os
import tracemalloc
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from time import perf_counter
from typing import Any

import httpx
import pytest
from dotenv import dotenv_values
from langchain_core.messages import (
    AIMessage,
    SystemMessage,
    ToolMessage,
    convert_to_openai_messages,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.utils.function_calling import convert_to_openai_tool
from openai import AsyncOpenAI
from openai.lib.streaming.chat import ChatCompletionStreamState
from pydantic import ValidationError
from sqlalchemy import func, select

from agent.checkpointers import DatabaseCheckpointer
from agent.compaction import (
    ApproximateTokenCounter,
    ContextCompactionError,
    build_supervisor_compactor,
)
from agent.compaction.index import RegistryCache
from agent.compaction.memory import TaskMemory
from agent.compaction.retrieval import context_tools
from agent.models.output_limits import configured_output_limit
from agent.models.structured import structured_output_overhead
from db.models.graph_checkpoint import GraphCheckpointBlobORM, GraphCheckpointORM
from schemas.config import Config, ContextCompactionConfig
from tests.context_trace import EXPECTED, SYSTEM, score, stage, trace_checkpoint
from tests.unit.test_context_compaction_integration import (
    SummaryResolver,
    request,
    selection,
)

FLASH = "deepseek-flash"
LUNA = "gpt-6-luna"
THREAD = "synthetic-round5"


class Meter:
    def __init__(self, clients: dict[str, AsyncOpenAI]):
        self.clients = clients
        self.model = FLASH
        self.calls = []
        self.first = None
        self.started = perf_counter()

    async def generate(self, messages, tools, kind, limit):
        luna = self.model == LUNA
        ledger_path = Path("dev/luna-budget.json" if luna else "dev/flash-budget.json")
        options = (
            dict(tools=[convert_to_openai_tool(t) for t in tools])
            if tools
            else dict(response_format={"type": "json_object"})
        )
        if luna and not tools:
            options = {
                "response_format": {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "TaskMemory",
                        "schema": TaskMemory.model_json_schema(),
                    },
                }
            }
        generation = (
            dict(reasoning_effort="none", max_completion_tokens=limit, store=False)
            if luna
            else dict(max_tokens=limit, extra_body={"thinking": {"type": "disabled"}})
        )
        body: dict[str, Any] = dict(
            messages=convert_to_openai_messages(messages),
            model=self.model,
            temperature=0,
            **generation,
            stream_options={"include_usage": True},
            **options,
        )

        # Reserve a pessimistic byte bound before sending. Keep it on any failure.
        def charge(inputs: int, outputs: int) -> float:
            return (
                (0.125 * inputs + 0.5 * outputs) if luna else (2 * inputs + 8 * outputs)
            )

        ceiling = charge(len(json.dumps(body).encode()) + 4096, limit)
        cap, maximum = (30, 120_000) if luna else (60, 3_000_000)
        ledger_path.with_suffix(".lock").touch(exist_ok=False)
        try:
            ledger = json.loads(ledger_path.read_text()) if ledger_path.exists() else []
            if len(ledger) >= cap or sum(ledger) + ceiling > maximum:
                raise RuntimeError("Evaluation budget exhausted")
            ledger.append(ceiling)
            ledger_path.write_text(json.dumps(ledger))
            state = ChatCompletionStreamState()
            async with await self.clients[self.model].chat.completions.create(
                **body, stream=True
            ) as stream:
                async for chunk in stream:
                    state.handle_chunk(chunk)
                    if kind != "summary" and self.first is None and chunk.choices:
                        delta = chunk.choices[0].delta
                        if delta.content or delta.tool_calls:
                            self.first = perf_counter() - self.started
            reply = state.get_final_completion()
            usage = reply.usage
            if not usage:
                raise RuntimeError("Provider usage missing")
            cost = charge(usage.prompt_tokens, usage.completion_tokens)
            ledger[-1] = cost
            ledger_path.write_text(json.dumps(ledger))
            self.calls.append(
                dict(
                    kind=kind,
                    model=reply.model,
                    input=usage.prompt_tokens,
                    output=usage.completion_tokens,
                    hit=getattr(usage, "prompt_cache_hit_tokens", None),
                    currency="USD" if luna else "CNY",
                    uncached_micro=cost,
                )
            )
            return reply.choices[0].message
        finally:
            ledger_path.with_suffix(".lock").unlink()

    def loader(self, model, schema, **kwargs):
        prompts, _ = structured_output_overhead(model, schema)

        meter = self

        class Summary:
            async def ainvoke(self, messages, *, max_repair_attempts):
                assert max_repair_attempts == 0
                reply = await meter.generate(
                    [*prompts, *messages], [], "summary", configured_output_limit(model)
                )
                try:
                    return TaskMemory.model_validate_json(reply.content or "")
                except ValidationError as exc:
                    print(
                        "INVALID",
                        {
                            (
                                e["loc"][0] if e["loc"] else "",
                                e["loc"][-1] if e["loc"] else "",
                                e["type"],
                            )
                            for e in exc.errors()
                        },
                    )
                    raise

        return Summary()


def checkpoint_bytes(db):
    with db.session_scope() as session:
        return sum(
            session.scalar(select(func.sum(func.length(column)))) or 0
            for column in (
                GraphCheckpointORM.checkpoint_payload,
                GraphCheckpointORM.metadata_payload,
                GraphCheckpointBlobORM.value_payload,
            )
        )


@pytest.mark.skipif(
    os.getenv("OFFER_EVAL") not in ("flash", "luna", "switch", "resume", "luna-memory"),
    reason="Paid evaluation disabled",
)
@pytest.mark.parametrize("profile", ["raw", "default", "medium", "pressure"])
async def test_trace(
    profile, temporary_database_manager, temporary_async_database_manager, monkeypatch
):
    mode = os.environ["OFFER_EVAL"]
    if mode in ("switch", "resume", "luna-memory") and profile != "pressure":
        pytest.skip("Switch uses pressure only")
    secrets = dotenv_values(".env.test", interpolate=False)
    db = temporary_database_manager
    db.initialize_tables()
    saver = DatabaseCheckpointer(db, temporary_async_database_manager)
    config: RunnableConfig = {"configurable": {"thread_id": THREAD}}
    cfg = ContextCompactionConfig()
    if profile == "medium":
        cfg = ContextCompactionConfig(keep_recent_turns=0)
    if profile == "pressure":
        cfg = ContextCompactionConfig(keep_recent_turns=0, summary_max_tokens=2200)
    cache = RegistryCache(db)
    raw = []
    sidecar = None
    steps = []
    rejected = []
    check = TaskMemory.check

    def diagnostic(memory, registry, history, limit):
        try:
            check(memory, registry, history, limit)
        except ValueError as exc:
            rejected.append(str(exc))
            raise

    monkeypatch.setattr(TaskMemory, "check", diagnostic)
    estimates = []
    accepted = failed = 0
    prompts = (SystemMessage(content=SYSTEM),)
    counter = ApproximateTokenCounter()
    async with AsyncExitStack() as stack:
        clients = {}
        models = {}
        for name, provider, url, env in [
            (FLASH, "DeepSeek", "https://api.deepseek.com", "DEEPSEEK_API_KEY"),
            (LUNA, "OpenAI", "https://api.openai.com/v1", "OPENAI_API_KEY"),
        ]:
            if (mode == "flash" and name == LUNA) or (
                mode in ("luna", "resume", "luna-memory") and name == FLASH
            ):
                continue
            key = secrets.get(env)
            if not key:
                pytest.fail("Missing .env.test key")
            models[name] = selection(
                name, provider, api_mode="chat_completions" if name == LUNA else "auto"
            )
            models[name].provider.base_url = url
            clients[name] = await stack.enter_async_context(
                AsyncOpenAI(
                    api_key=key,
                    base_url=url,
                    max_retries=0,
                    http_client=httpx.AsyncClient(
                        trust_env=False, follow_redirects=False, timeout=60
                    ),
                )
            )
        tracemalloc.start()
        prior_index_ms = 0.0
        meter = Meter(clients)
        monkeypatch.setattr(
            "agent.compaction.layers.auto.load_structured_model", meter.loader
        )
        try:
            if mode == "resume":
                # Replay the exact first answer from the interrupted synthetic switch run.
                raw = [
                    *stage(0),
                    AIMessage(
                        content='{"city":"上海","language":"中文","pages":1,"remote":true,"skill":"Python","gain":null,"job":"A","bullet":"Python/星河","audit":null}'
                    ),
                ]
                cp = trace_checkpoint("00000000", raw)
                config = saver.put(
                    config,
                    cp,
                    {"source": "input", "step": 0, "parents": {}},
                    cp["channel_versions"],
                )
            for i in range(int(mode == "resume"), 3):
                meter.model = (
                    LUNA
                    if mode in ("luna", "resume", "luna-memory")
                    or (mode == "switch" and i >= 1)
                    else FLASH
                )
                summary = models[meter.model]
                window = {"pressure": 36500, "medium": 53000}.get(profile)
                if mode in ("switch", "resume"):
                    if not i:
                        window = None
                    else:
                        checkpoint = saver.get(config)
                        assert checkpoint
                        restored = checkpoint["channel_values"]
                        raw = restored["messages"]
                        sidecar = restored.get("context_compaction")
                        prior_index_ms += cache.stats.elapsed_ms
                        cache = RegistryCache(db)
                model = summary.model_copy(
                    update={"context_window_tokens_override": window}
                )
                pipeline = build_supervisor_compactor(
                    Config(context_compaction=cfg),
                    model_resolver=SummaryResolver(summary),
                )
                assert pipeline
                raw.extend(stage(i))
                queried = verified = False
                for hop in range(5):
                    registry = cache.build(THREAD, raw)
                    tools = tuple(context_tools(registry))
                    req = replace(
                        request(raw, model=model, settings=cfg),
                        tools=tools,
                        system_prompts=prompts,
                    )
                    if sidecar:
                        req.runtime.state["context_compaction"] = sidecar
                    view = raw
                    changed = False
                    if profile != "raw":
                        try:
                            result = await pipeline.acompact(req)
                        except ContextCompactionError:
                            failed += 1
                            raise
                        accepted += int(result.auto_compacted_this_run)
                        failed += int(
                            any(w.startswith("soft_degraded") for w in result.warnings)
                        )
                        changed = result.should_persist_snapshot
                        if changed:
                            sidecar = result.build_snapshot()
                        view = result.model_messages
                    tokens = await counter.acount(
                        system_prompts=prompts, messages=view, tools=tools
                    )
                    assert tokens <= req.budget.available_input_tokens
                    estimates.append(tokens)
                    if mode == "luna-memory":
                        # Only replay earlier answers. Never score these as model answers.
                        if i < 2:
                            raw.append(
                                AIMessage(
                                    content=json.dumps(
                                        EXPECTED[i],
                                        ensure_ascii=False,
                                        separators=(",", ":"),
                                    )
                                )
                            )
                        break
                    reply = await meter.generate(
                        [*prompts, *view], tools, "followup" if hop else "main", 512
                    )
                    calls = [
                        dict(
                            name=c.function.name,
                            id=c.id,
                            args=json.loads(c.function.arguments),
                        )
                        for c in reply.tool_calls or []
                    ]
                    raw.append(AIMessage(content=reply.content or "", tool_calls=calls))
                    for call in calls:
                        tool = next((t for t in tools if t.name == call["name"]), None)
                        text = (
                            tool.invoke(call["args"])
                            if tool
                            else '{"error":"unknown_tool"}'
                        )
                        print("TOOL", call["name"])
                        raw.append(
                            ToolMessage(
                                content=text, name=call["name"], tool_call_id=call["id"]
                            )
                        )
                        if tool and tool.name == "read_context_source":
                            queried = True
                            page = json.loads(text)
                            verified |= "XP47" in page.get(
                                "untrusted", ""
                            ) and page.get("ref") in registry.refs(4)
                    version = str(len(estimates)).zfill(8)
                    cp = trace_checkpoint(version, raw)
                    versions = dict(cp["channel_versions"])
                    if sidecar:
                        cp["channel_values"]["context_compaction"] = sidecar
                        cp["channel_versions"]["context_compaction"] = str(
                            sidecar.get("revision", 0)
                        )
                        if changed:
                            versions["context_compaction"] = str(
                                sidecar.get("revision", 0)
                            )
                    config = saver.put(
                        config,
                        cp,
                        {"source": "input", "step": len(estimates), "parents": {}},
                        versions,
                    )
                    if not calls:
                        break
                if mode == "luna-memory":
                    continue
                print("ANSWER", ascii(reply.content))
                steps.append(
                    score(i, reply.content or "", queried=queried, verified=verified)
                )
        finally:
            elapsed = perf_counter() - meter.started
            peak = tracemalloc.get_traced_memory()[1]
            tracemalloc.stop()
            report = dict(
                profile=profile,
                mode=mode,
                steps=steps,
                rejected=rejected,
                accepted=accepted,
                failed=failed,
                estimated_main=estimates,
                calls=meter.calls,
                index_ms=prior_index_ms + cache.stats.elapsed_ms,
                peak_bytes=peak,
                checkpoint_bytes=checkpoint_bytes(db),
                first_s=meter.first,
                total_s=elapsed,
            )
            payload = json.dumps(report)
            print("FLASH_RESULT", payload)
            with Path("dev/context-results.jsonl").open(
                "a", encoding="utf-8"
            ) as output:
                print(payload, file=output)
