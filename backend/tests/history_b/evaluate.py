"""Offline preflight and opt-in paid replay of frozen history-b with read-only tools."""

import argparse
import asyncio
import hashlib
import json
import re
import time
from contextvars import ContextVar
from dataclasses import replace
from functools import cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
from dotenv import dotenv_values
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    convert_to_openai_messages,
    messages_from_dict,
)
from langchain_core.utils.function_calling import convert_to_openai_tool
from openai import APIConnectionError, APIStatusError, AsyncOpenAI

from agent.agents.supervisor.agent import _system_prompt
from agent.compaction import ContextCompactionError, build_supervisor_compactor
from agent.compaction.budget import DefaultContextBudgetPolicy
from agent.compaction.index import RegistryCache
from agent.compaction.layers.auto import AutoCompactLayer, generation_limit
from agent.compaction.pipeline import PipelineCompactor
from agent.compaction.retrieval import context_tools
from agent.models.output_limits import configured_output_limit
from db.engine import DatabaseManager
from schemas.config import Config, ContextCompactionConfig, SQLiteDatabaseConfig
from schemas.model_selection import ThinkingSettings
from tests.history_b.assemble import save
from tests.history_b.audit import _local_o200k_encoding
from tests.history_b.materials import MODEL, ROOT
from tests.unit.test_context_compaction_integration import (
    SummaryResolver,
    request,
    selection,
)

OUT = ROOT / "evaluation"
DEFAULT_STEPS = 100
AB_MODES = ("A", "B", "B-auto", "B-manual", "B-chain")
# Conservative bound observed during round four, independent of the shared window.
REPLAY_INPUT_LIMIT = 922_000
_encoding = cache(_local_o200k_encoding)
CURRENT: ContextVar["Trial"] = ContextVar("trial")
CFG = ContextCompactionConfig()
BASE = selection(MODEL, api_mode="responses")
BASE.thinking = ThinkingSettings(type="effort", value="low")
BASE.provider.base_url = "https://api.openai.com/v1"


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def _items(messages):
    items = []
    for m in convert_to_openai_messages(messages):
        if m["role"] == "tool":
            items.append(
                dict(
                    type="function_call_output",
                    call_id=m["tool_call_id"],
                    output=m["content"],
                )
            )
            continue
        if m.get("content"):
            items.append(dict(role=m["role"], content=m["content"]))
        for tc in m.get("tool_calls", []):
            items.append(dict(type="function_call", call_id=tc["id"], **tc["function"]))
    return items


def _tools(tools):
    return [
        dict(
            type="function",
            strict=False,
            **convert_to_openai_tool(t)["function"],
        )
        for t in tools
    ]


def _wire(items, tools):
    return json.dumps([items, tools], ensure_ascii=False, separators=(",", ":"))


def _wire_tokens(items, tools) -> int:
    # Count decoded field values as in audit.py. JSON-escaping a tool result twice
    # charges for transport backslashes that never reach the model.
    encoding = _encoding()
    total = 3
    for item in items:
        total += 3
        for value in item.values():
            if value is not None:
                text = (
                    value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                )
                total += len(encoding.encode_ordinary(text))
    if tools:
        total += len(
            encoding.encode_ordinary(
                json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
            )
        )
    return total


class ReplayCounter:
    """Estimate the actual text-only Responses payload, including schemas."""

    async def acount(self, *, system_prompts, messages, tools) -> int:
        return _wire_tokens(_items([*system_prompts, *messages]), _tools(tools))


def ab_pipeline(mode: str, model=BASE) -> PipelineCompactor:
    if mode not in AB_MODES:
        raise ValueError(mode)
    counter = ReplayCounter()
    layers = (
        ()
        if mode == "A"
        else (
            AutoCompactLayer(
                model_resolver=SummaryResolver(model),
                budget_policy=DefaultContextBudgetPolicy(CFG),
                token_counter=counter,
                full_history=True,
            ),
        )
    )
    return PipelineCompactor(token_counter=counter, layers=layers)


def step_metrics(data: dict[str, Any], limit: int) -> dict[str, Any]:
    """Count completed model turns, including a final answer and any replayed prefix."""
    calls = [c for c in data["calls"] if "usage" in c]
    used = sum(c["kind"] in ("main", "followup") for c in calls)
    return dict(
        step_limit=limit,
        steps_used=used,
        answer_step=used if data["complete"] else None,
        tool_calls=len(data["reads"]),
        summary_calls=sum(c["kind"] == "summary" for c in calls),
        retries=sum(c.get("retries", 0) for c in data["calls"]),
    )


class Trial:
    def __init__(
        self,
        db,
        api,
        size,
        mode,
        rep,
        *,
        offline=False,
        window_folder: str | None = None,
        steps: int = DEFAULT_STEPS,
    ):
        self.api = None if offline else api
        root = ROOT / "windows" if window_folder else ROOT
        folder_out = (
            root / ("preflight-v5" if offline else "evaluation-v5")
            if mode in AB_MODES
            else OUT
        )
        if BASE.thinking and BASE.thinking.value in ("medium", "xhigh"):
            folder_out = folder_out / str(BASE.thinking.value)
        if mode in AB_MODES and mode != "B-chain":
            folder_out /= f"steps-{steps}"
        folder_out.mkdir(parents=True, exist_ok=True)
        self.path = folder_out / f"{window_folder or size}-{mode}-{rep}.json"
        self.data: dict[str, Any] = dict(
            size=size,
            mode=mode,
            rep=rep,
            offline=offline,
            effort=BASE.thinking.value if BASE.thinking else "low",
            calls=[],
            reads=[],
            hops=[],
            complete=False,
        )
        folder = root / "sets" / (window_folder or f"{size}k")
        cut = next(
            c
            for c in _read(folder.parent / "cuts.json")
            if c["target"] == size * 1000
            and (not window_folder or c["folder"] == window_folder)
        )
        body = (folder / "messages.jsonl").read_bytes()
        assert hashlib.sha256(body).hexdigest() == cut["sha256"]
        self.data["sha256"] = cut["sha256"]
        self.raw = messages_from_dict([json.loads(x) for x in body.splitlines()])
        self.task = _read(folder / "task.json")["user"]
        self.model = BASE
        if window_folder:
            self.thread = cut["thread_id"]
            self.model = BASE.model_copy(
                update={
                    "context_window_tokens_override": cut["target"],
                    "max_input_tokens_override": cut["input_cap"],
                }
            )
            self.data.update(window=cut["target"], window_folder=window_folder)
        else:
            self.thread = _read(folder / "recovery.json")["thread_id"]
        self.cache = RegistryCache(db)
        self.pipeline = (
            ab_pipeline(mode, self.model)
            if mode in AB_MODES
            else build_supervisor_compactor(
                Config(context_compaction=CFG), model_resolver=SummaryResolver(BASE)
            )
        )
        assert self.pipeline
        self.snapshot = None
        self.cached = []
        self.steps = steps
        self.locators = False
        self.prefetch = False
        self.cap_probe = False
        self.floor_probe = False
        self.start = time.monotonic()

    def record(self) -> None:
        if self.data.get("mode") not in ("chain", "B-chain", "dry"):
            self.data.update(step_metrics(self.data, self.steps))
        self.data["seconds"] = time.monotonic() - self.start
        tmp = self.path.with_suffix(".tmp")
        save(tmp, self.data)
        for attempt in range(8):
            try:
                tmp.replace(self.path)
                return
            except PermissionError:
                if attempt == 7:
                    raise
                time.sleep(0.05)

    async def infer(self, messages, tools, kind, limit):
        if kind == "summary":
            assert self.task not in str(messages)
        else:
            assert (
                sum(
                    isinstance(x, HumanMessage) and x.content == self.task
                    for x in messages
                )
                == 1
            )
        if self.cached:
            saved, reads = self.cached.pop(0)
            assert saved["kind"] == kind and saved["limit"] == limit
            self.data["calls"].append(saved)
            msg = SimpleNamespace(
                content=saved["text"],
                tool_calls=[
                    SimpleNamespace(
                        id=c["id"],
                        function=SimpleNamespace(
                            name=c["name"], arguments=json.dumps(c["args"])
                        ),
                    )
                    for c in reads
                ],
            )
            u = saved["usage"]
            return (
                msg,
                SimpleNamespace(
                    **(
                        u
                        | {
                            "input_tokens_details": SimpleNamespace(
                                **u["input_tokens_details"]
                            )
                        }
                    )
                ),
                saved["finish"],
            )
        items = _items(messages)
        body: dict[str, Any] = dict(
            model=MODEL,
            reasoning={"effort": self.data.get("effort", "low")},
            store=False,
            max_output_tokens=limit,
            input=items,
        )
        if tools:
            body["tools"] = _tools(tools)
        t = time.monotonic()
        call: dict[str, Any] = dict(
            kind=kind,
            effort=body["reasoning"]["effort"],
            limit=limit,
            hop=len(self.data["hops"]) - 1,
            retries=0,
        )
        self.data["calls"].append(call)
        if self.data.get("mode") in AB_MODES:
            wire = _wire(items, body.get("tools", []))
            tokens = _wire_tokens(items, body.get("tools", []))
            call.update(
                wire_estimate=tokens,
                wire_sha256=hashlib.sha256(wire.encode()).hexdigest(),
                input_limit=REPLAY_INPUT_LIMIT,
            )
            if (
                tokens > REPLAY_INPUT_LIMIT
                and not self.data["offline"]
                and self.api is not None
                and self.data["effort"] in ("medium", "xhigh")
            ):
                try:
                    counted = await self.api.responses.input_tokens.count(
                        **{
                            k: v
                            for k, v in body.items()
                            if k in {"input", "model", "tools", "reasoning"}
                        }
                    )
                    tokens = counted.input_tokens
                    call["provider_count"] = tokens
                except (APIConnectionError, APIStatusError) as exc:
                    call["count_error"] = type(exc).__name__
            if tokens > REPLAY_INPUT_LIMIT:
                call["error"] = "input_capacity"
                self.data["capacity_exceeded"] = kind
                raise ContextCompactionError(
                    f"{kind} input {tokens} exceeds {REPLAY_INPUT_LIMIT}"
                )
            if self.data["offline"]:
                call["simulated"] = True
                content = (
                    "<decision>Offline replay</decision>\n\nContinue the historical task."
                    if kind == "summary"
                    else "offline"
                )
                msg = SimpleNamespace(content=content, tool_calls=[])
                usage = SimpleNamespace(
                    input_tokens=tokens,
                    output_tokens=0,
                    total_tokens=tokens,
                    input_tokens_details=None,
                )
                return msg, usage, "stop"
        self.record()
        if self.api is None:
            raise RuntimeError("Offline trials cannot call the provider")
        for i in range(25):
            try:
                res = await self.api.responses.create(**body)
                break
            except (APIConnectionError, APIStatusError) as e:
                status = getattr(e, "status_code", None)
                if status == 429 and not i:
                    print(self.path.name, "rate limited", flush=True)
                call.update(
                    error=type(e).__name__, status=status, code=getattr(e, "code", None)
                )
                self.record()
                if i == 24 or not (
                    isinstance(e.__cause__, httpx.ConnectError) or status == 429
                ):
                    raise
                call["retries"] += 1
                await asyncio.sleep(
                    min(30, 5 + i * 3) if status == 429 else min(10, 2**i)
                )
        msg = SimpleNamespace(
            content=res.output_text,
            tool_calls=[
                SimpleNamespace(id=c.call_id, function=c)
                for c in res.output
                if c.type == "function_call"
            ],
        )
        usage = res.usage
        assert usage
        call.pop("error", None)
        call.update(
            model=res.model,
            usage=usage.model_dump(),
            text=msg.content,
            seconds=time.monotonic() - t,
            finish="stop" if res.status == "completed" else "length",
        )
        self.record()
        return msg, usage, call["finish"]

    def index_hint(self, registry):
        # Derived solely from the request and accessible historical sources.
        codes = set(re.findall(r"GR-\d+", self.task))
        labels = []
        for src in registry.sources.values():
            if src.kind == "jd":
                header = json.loads(src.text)["raw_text"][:250]
                labels.extend(
                    f"{code} raw_text {src.ref}" for code in codes if code in header
                )
            if src.kind == "attachment" and "简历" in src.label:
                labels.append(f"{src.label} {src.ref}")
            if src.kind == "user" and src.label.startswith("query "):
                question = self.raw[registry.origins[src.ref]].artifact["question"]
                if question in self.task:
                    labels.append(f"{question} {src.ref}")
        self.data["locators"] = labels
        return SystemMessage(
            content="历史工具索引（按时间顺序），仅列定位符，请用 read_context_source 核对原文。\n"
            + "\n".join(labels)
        )

    async def prepare(self, model, estimate=False, manual=False):
        registry = self.cache.build(self.thread, self.raw)
        tools = tuple(context_tools(registry))
        trace = {}
        req = request(self.raw, model=model, settings=CFG)
        if self.floor_probe and self.data["probes"][-1] == 1000:
            req = replace(req, budget=replace(req.budget, summary_base_tokens=16001))
        prompts = tuple(_system_prompt(req.runtime))
        req = replace(
            req,
            tools=tools,
            system_prompts=prompts,
            trace=trace,
            thread_id=self.thread,
            estimate_only=estimate or self.data["mode"] == "A",
            manual=manual,
        )
        if self.snapshot:
            req.runtime.state["context_compaction"] = self.snapshot
        info: dict[str, Any] = dict(
            B=req.budget.available_input_tokens,
            H=req.budget.trigger_input_tokens,
            trace=trace,
            manual=manual,
        )
        if isinstance(self.pipeline, PipelineCompactor):
            info["enabled_layers"] = [layer.name for layer in self.pipeline.layers]
        self.data["hops"].append(info)
        if self.data["mode"] == "raw" and not estimate:
            return [*prompts, *self.raw], tools, req.budget.request_output_limit
        assert self.pipeline
        try:
            result = await self.pipeline.acompact(req)
        except ContextCompactionError as exc:
            if "summary input exceeds" in str(exc):
                self.data["capacity_exceeded"] = "summary"
            raise
        if self.data["mode"] in AB_MODES:
            if (
                not (estimate or manual)
                and self.data["mode"] == "B-auto"
                and not self.snapshot
                and not result.auto_compacted_this_run
            ):
                raise RuntimeError("B-auto did not trigger an initial handoff")
            assert set(result.applied_layers) <= {"auto_compact"}
            if self.data["mode"] == "A":
                assert not result.applied_layers and not self.snapshot
            if (
                not (estimate or manual)
                and result.compacted_tokens > req.budget.available_input_tokens
            ):
                self.data["capacity_exceeded"] = "main"
                info["tokens"] = result.compacted_tokens
                raise ValueError("Main request exceeds the configured input capacity")
        info.update(
            tokens=result.compacted_tokens,
            layers=result.applied_layers,
            accepted=result.auto_compacted_this_run,
        )
        if result.should_persist_snapshot:
            self.snapshot = result.build_snapshot()
            info.update(
                coverage=self.snapshot.get("source_message_count"),
                summary=self.snapshot.get("summary"),
            )
        hints = (
            [self.index_hint(registry)]
            if self.locators and not (estimate or manual)
            else []
        )
        return (
            [*prompts, *hints, *result.model_messages],
            tools,
            req.budget.request_output_limit,
        )

    async def run(self):
        CURRENT.set(self)
        mode = self.data["mode"]
        self.raw.append(HumanMessage(content=self.task, id="history-b-evaluation"))
        await self.prepare(self.model, estimate=True)
        pre = self.data["hops"].pop()
        self.data["initial"] = pre
        if mode == "dry":
            print(self.data["size"], pre, flush=True)
            return
        model = self.model
        if mode in ("auto", "B-auto") and not self.data.get("window_folder"):
            # Keep H below the measured T with unchanged production ratios.
            window = max(64000, 30000 + pre["tokens"])
            model = BASE.model_copy(update={"context_window_tokens_override": window})
            self.data["window"] = window
            if (
                pre["tokens"]
                < DefaultContextBudgetPolicy(CFG).resolve(model).trigger_input_tokens
            ):
                raise ValueError("Below minimum automatic threshold")
        if mode in ("manual", "B-manual"):
            task = self.raw.pop()
            await self.prepare(model, manual=True)
            self.raw.append(task)
            if not self.snapshot:
                raise RuntimeError("No manual handoff")
        for hop in range(self.steps):
            messages, tools, limit = await self.prepare(model)
            if self.prefetch:
                registry = self.cache.build(self.thread, self.raw)
                self.index_hint(registry)
                calls = []
                evidence = []
                for i, label in enumerate(self.data["locators"]):
                    ref = label.split()[-1]
                    args = {"ref": ref, "version": registry.sources[ref].version}
                    if ref.startswith("jd_"):
                        args["field"] = "raw_text"
                    cid = f"prefetch_{i}"
                    page = tools[1].invoke(args)
                    assert "untrusted" in json.loads(page)
                    calls.append(dict(id=cid, name=tools[1].name, args=args))
                    self.data["reads"].append(dict(hop=-1, **calls[-1], page=page))
                    evidence.append(
                        ToolMessage(content=page, name=tools[1].name, tool_call_id=cid)
                    )
                messages.extend([AIMessage(content="", tool_calls=calls), *evidence])
                tools = ()
            reply, _, finish = await self.infer(
                messages, tools, "followup" if hop else "main", limit or 20000
            )
            if not reply.tool_calls:
                self.data.update(
                    answer=reply.content,
                    complete=bool(reply.content and finish == "stop"),
                )
                return
            calls = [
                dict(
                    name=c.function.name, id=c.id, args=json.loads(c.function.arguments)
                )
                for c in reply.tool_calls
            ]
            self.raw.append(AIMessage(content=reply.content or "", tool_calls=calls))
            for c in calls:
                tool = next((t for t in tools if t.name == c["name"]), None)
                page = tool.invoke(c["args"]) if tool else '{"error":"unknown_tool"}'
                self.data["reads"].append(dict(hop=hop, **c, page=page))
                self.raw.append(
                    ToolMessage(content=page, name=c["name"], tool_call_id=c["id"])
                )
            self.record()
        self.data["error"] = "hop_limit"

    async def chain(self, db):
        """Only commit the prefix, never carry a probe question into the next cut."""
        CURRENT.set(self)
        model = BASE.model_copy(update={"context_window_tokens_override": 64000})
        last = []
        self.data["probes"] = []
        for size in [64, 128, 256, 512, 900, 1000]:
            source = Trial(
                db,
                self.api,
                size,
                self.data["mode"],
                self.data["rep"],
                offline=self.data["offline"],
            )
            assert source.raw[: len(last)] == last
            last = source.raw
            self.raw = [
                *last,
                HumanMessage(content=source.task, id="history-b-evaluation"),
            ]
            self.task = source.task
            self.data["probes"].append(size)
            messages, _, _ = await self.prepare(model)
            assert messages[-1].content == self.task
            if self.data["mode"] == "B-chain" and not self.data["hops"][-1]["accepted"]:
                raise RuntimeError(f"Missing automatic handoff at {size}k")
            if self.data["hops"][-1]["accepted"]:
                assert self.snapshot and self.snapshot["source_message_count"] == len(
                    last
                )
            self.record()
        self.data["complete"] = True

    def resume(self, old):
        assert old["sha256"] == self.data["sha256"]
        self.data["prior_error"] = old.get("error")
        self.data["prior_seconds"] = old["seconds"]
        pos = 0
        for c in old["calls"]:
            if "usage" not in c:
                break
            reads = []
            if c["kind"] != "summary":
                reads = [a for a in old["reads"] if a["hop"] == pos]
                if not reads:
                    break
                pos += 1
            self.cached.append((c, reads))
        self.data["replayed"] = len(self.cached)


def _loader(model, **kwargs):
    class Summary:
        async def ainvoke(self, messages, **kwargs):
            msg, u, f = await CURRENT.get().infer(
                messages, [], "summary", configured_output_limit(model)
            )
            return AIMessage(
                content=msg.content or "",
                response_metadata={"finish_reason": f},
                usage_metadata={
                    "input_tokens": u.input_tokens,
                    "output_tokens": u.output_tokens,
                    "total_tokens": u.total_tokens,
                    "input_token_details": {
                        "cache_read": getattr(
                            u.input_tokens_details, "cached_tokens", 0
                        )
                        or 0
                    },
                },
            )

    return Summary()


def _limit(before: int) -> int:
    trial = CURRENT.get()
    if trial.cap_probe and trial.data["probes"][-1] >= 900:
        return 16000
    return generation_limit(before)


async def main(args):
    if args.steps < 1:
        raise ValueError("--steps must be positive")
    BASE.thinking = ThinkingSettings(type="effort", value=args.effort)
    OUT.mkdir(exist_ok=True)
    key = (
        dotenv_values(".env.test", interpolate=False).get("OPENAI_API_KEY")
        if args.live
        else "disabled"
    )
    if not key:
        raise RuntimeError("Missing test key")
    ab = any(m in AB_MODES for m in args.mode)
    if ab:
        if not all(m in AB_MODES for m in args.mode) or any(
            (
                args.cap_probe,
                args.floor_probe,
                args.locators,
                args.prefetch,
                args.extend,
                args.long,
                args.retry_file,
                args.interrupted,
            )
        ):
            raise ValueError("Run isolated A/B modes without legacy experiments")
        (ROOT / ("evaluation-v5" if args.live else "preflight-v5")).mkdir(exist_ok=True)
    if not ab and not args.live and args.mode != ["dry"]:
        raise ValueError("Use --live for paid calls")
    if args.windows and not set(args.mode) <= {"A", "B", "B-auto", "B-manual"}:
        raise ValueError("Use independent A/B modes for the window cuts")
    root = ROOT / "windows" if args.windows else ROOT
    manager = DatabaseManager(
        SQLiteDatabaseConfig(path=str((root / "replay/history.sqlite3").resolve()))
    )
    gate = asyncio.Semaphore(args.workers)
    async with AsyncOpenAI(
        api_key=key,
        base_url="https://api.openai.com/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(
            trust_env=False,
            follow_redirects=False,
            timeout=600 if args.effort in ("medium", "xhigh") else 240,
        ),
    ) as api:

        async def trial(size, mode, rep):
            async with gate:
                window_folder = None
                if args.windows:
                    window_folder = (
                        "1000k-luna"
                        if size == 1000 and args.windows == "luna"
                        else f"{size}k"
                    )
                item = Trial(
                    manager,
                    api,
                    size,
                    mode,
                    rep,
                    offline=not args.live,
                    window_folder=window_folder,
                    steps=args.steps,
                )
                if args.cap_probe or args.floor_probe:
                    assert mode == "chain"
                    old = _read(
                        item.path.with_suffix(".cap.json")
                        if args.floor_probe
                        else item.path
                    )
                    assert old["probes"][:5] == [64, 128, 256, 512, 900]
                    if args.floor_probe:
                        assert old["hops"][4]["accepted"]
                    item.resume(
                        dict(
                            old,
                            calls=[
                                c
                                for c in old["calls"]
                                if c["hop"] < (5 if args.floor_probe else 4)
                            ],
                        )
                    )
                    item.cap_probe = True
                    item.floor_probe = args.floor_probe
                    item.path = item.path.with_suffix(
                        ".floor.json" if args.floor_probe else ".cap.json"
                    )
                if args.locators or args.prefetch:
                    if not item.path.exists():
                        return
                    old = _read(item.path)
                    if not any(h.get("summary") for h in old["hops"]):
                        return
                    item.resume(
                        dict(
                            old,
                            calls=[c for c in old["calls"] if c["kind"] == "summary"],
                        )
                    )
                    item.locators = args.locators
                    item.prefetch = args.prefetch
                    item.path = item.path.with_suffix(
                        ".evidence.json" if args.prefetch else ".hint.json"
                    )
                if args.extend:
                    if not item.path.exists():
                        return
                    previous = item.path.with_suffix(".extended.json")
                    if args.retry_file:
                        previous = item.path.with_suffix(args.retry_file)
                    old = _read(
                        previous
                        if (args.long or args.retry_file) and previous.exists()
                        else item.path
                    )
                    if not args.interrupted and old.get("error") not in (
                        "hop_limit",
                        "RateLimitError",
                        "APIConnectionError",
                        "APITimeoutError",
                        "InternalServerError",
                        "PermissionError",
                    ):
                        return
                    if old["complete"]:
                        return
                    item.resume(old)
                    item.path = item.path.with_suffix(
                        ".long.json" if args.long else ".extended.json"
                    )
                    if args.retry_file:
                        item.path = item.path.with_suffix(".retry.json")
                if item.path.exists() and args.live and mode != "dry":
                    return
                try:
                    if mode in ("chain", "B-chain"):
                        await item.chain(manager)
                    else:
                        await item.run()
                except Exception as e:
                    item.data.update(error=type(e).__name__)
                    if not isinstance(e, (APIStatusError, APIConnectionError)):
                        item.data["detail"] = str(e)[:300]
                    print(
                        item.path.name,
                        type(e).__name__,
                        item.data.get("detail", ""),
                        flush=True,
                    )
                finally:
                    if ab and not args.live:
                        item.data["preflight_passed"] = item.data["complete"]
                        item.data["complete"] = False
                        item.data.pop("answer", None)
                    item.record()
                    print(
                        item.path.name,
                        f"steps={item.data['steps_used']}/{item.steps}"
                        if "steps_used" in item.data
                        else f"calls={len(item.data['calls'])}",
                        item.data.get("preflight_passed", item.data["complete"]),
                        flush=True,
                    )

        with (
            patch("agent.compaction.layers.auto.load_chat_model", _loader),
            patch("agent.compaction.layers.auto.generation_limit", _limit),
        ):
            await asyncio.gather(
                *(
                    trial(s, m, r)
                    for r in args.reps
                    for s in args.sizes
                    for m in args.mode
                    if m != "B-chain" or s == max(args.sizes)
                )
            )
    manager.dispose()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument(
        "--sizes", type=int, nargs="+", default=[1000, 900, 512, 256, 128, 64]
    )
    p.add_argument(
        "--mode",
        nargs="+",
        choices=[*AB_MODES, "dry", "raw", "default", "auto", "manual", "chain"],
        default=["dry"],
    )
    p.add_argument("--reps", nargs="+", type=int, default=[1])
    p.add_argument("--workers", type=int, default=6)
    p.add_argument("--effort", choices=["low", "medium", "xhigh"], default="low")
    p.add_argument(
        "--windows",
        choices=["shared", "luna"],
        help="Use fixed-window cuts for both models; luna adds the 922k limit at 1M",
    )
    p.add_argument("--live", action="store_true")
    p.add_argument("--locators", action="store_true")
    p.add_argument("--prefetch", action="store_true")
    p.add_argument("--cap-probe", action="store_true")
    p.add_argument("--floor-probe", action="store_true")
    p.add_argument("--extend", action="store_true")
    p.add_argument("--long", action="store_true")
    p.add_argument("--interrupted", action="store_true")
    p.add_argument("--retry-file", choices=[".long.json", ".extended.json"])
    p.add_argument(
        "--steps",
        type=int,
        default=DEFAULT_STEPS,
        help="Main-model turn limit including the final answer (default: %(default)s)",
    )
    asyncio.run(main(p.parse_args()))
