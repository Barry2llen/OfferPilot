"""Single-process chat scheduling, replay and checkpoint termination."""

from __future__ import annotations

import asyncio
import secrets
from collections import deque
from collections.abc import AsyncGenerator, Callable, Sequence
from dataclasses import dataclass, field
from time import monotonic
from typing import Any, cast
from uuid import uuid4

from langchain_core.messages import BaseMessage, ToolMessage, messages_from_dict
from langgraph.graph.message import add_messages
from langgraph.graph.state import CompiledStateGraph

from agent.base import BaseAgentState
from agent.compaction.durable import (
    FORMAT_VERSION,
    normalized_revision,
    read_snapshot,
    valid_empty_memory,
)
from agent.compaction.sources import SourceRegistry
from agent.graphs.model_call import ModelCallGraph
from agent.interactions import (
    InteractionBroker,
    InteractionContext,
    InteractionError,
    interaction_context,
)
from db.engine import DatabaseManager
from db.repositories import (
    ChatFileRepository,
    ChatThreadFileRepository,
    ModelSelectionRepository,
)
from db.repositories.chat_run_repository import ChatRunRecord, ChatRunRepository
from schemas.ai import CompactChatRequest, CompactChatResponse
from schemas.config import Config
from schemas.model_selection import ModelSelection, ThinkingSettings
from services.chat_events import (
    extract_chunk_reasoning,
    extract_chunk_text,
    extract_content,
    extract_event_output,
)
from services.chat_file_service import ChatFileService
from services.model_capacity_service import ModelCapacityService
from services.model_selection_service import ModelSelectionService
from services.shell import workspace
from utils.i18n import localize_error, public_run_error, translate
from utils.logger import logger
from utils.stream import render_sse_event, to_jsonable
from utils.tool_outputs import (
    ANALYSIS_TOOL_NAMES,
    ATTACHMENT_TOOL_NAMES,
    SEARCH_RESULT_TOOL_NAMES,
    is_tool_output_error,
    summarize_tool_output,
)

_THREAD_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"


def _thread_candidate() -> str:
    return "".join(secrets.choice(_THREAD_ALPHABET) for _ in range(6))


TERMINAL = {"completed", "failed", "cancelled", "interrupted"}


def apply_thinking_override(
    selection: ModelSelection, override: dict[str, Any] | None
) -> ModelSelection:
    if override is None:
        return selection
    default_types = {
        "openai": "effort",
        "openai compatible": "effort",
        "openai-compatible": "effort",
        "google": "level",
        "deepseek": "deepseek",
        "anthropic": "adaptive",
    }
    thinking = selection.thinking or ThinkingSettings.model_validate(
        {"type": default_types[selection.provider.provider.lower()]}
    )
    updated = thinking.model_copy(update={"value": override.get("value")})
    return ModelSelection.model_validate(
        {
            **selection.model_dump(),
            "thinking": updated.model_dump(),
            "capacity_discovery": ModelCapacityService.matching_discovery(selection),
        }
    )


@dataclass
class ChatRun:
    row: ChatRunRecord
    task: asyncio.Task[None] | None = None
    events: deque[tuple[int, str, int]] = field(default_factory=deque)
    subscribers: set[asyncio.Queue[str | None]] = field(default_factory=set)
    sequence: int = 0
    event_bytes: int = 0
    projection: list[dict[str, Any]] = field(default_factory=list)
    finished_at: float | None = None
    status_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_requested: bool = False
    open_tools: dict[str, str] = field(default_factory=dict)
    ended_tools: set[str] = field(default_factory=set)
    tool_analysis: dict[str, dict[str, Any]] = field(default_factory=dict)
    done: asyncio.Event = field(default_factory=asyncio.Event)


class ChatRunManager:
    def __init__(
        self,
        *,
        config: Config,
        database: DatabaseManager,
        agent: Any,
        model_call: ModelCallGraph | None = None,
    ) -> None:
        self.config = config
        self.limits = config.chat_runs
        self.database = database
        self.agent = agent
        self.model_call = model_call
        self.compacting: dict[str, asyncio.Task] = {}
        self.repository = ChatRunRepository(database)
        self.repository.recover()
        self.runs: dict[str, ChatRun] = {}
        self.queues: dict[str, deque[str]] = {}
        self.active: dict[str, str] = {}
        self.blocked: set[str] = set()
        self.deleting: set[str] = set()
        self.closing = False
        self.admission_lock = asyncio.Lock()
        self.admissions: set[asyncio.Task] = set()
        self.admission_keys: dict[str, tuple[str, asyncio.Task]] = {}
        self.thread_admissions: dict[str, set[asyncio.Task]] = {}
        self.thread_locks: dict[str, asyncio.Lock] = {}
        self.deletions: dict[str, asyncio.Task[bool]] = {}
        self.broker = InteractionBroker(
            self.publish,
            limit=self.limits.max_pending_inputs,
            timeout=self.limits.input_timeout_seconds,
        )

    async def lookup_key(self, key: str, fingerprint: str) -> dict[str, Any] | None:
        row = await asyncio.to_thread(self.repository.by_key, key)
        if row and row["fingerprint"] != fingerprint:
            raise InteractionError(
                "The idempotency key was used for a different request."
            )
        return self.describe(row) if row else None

    def _thread_taken(self, candidate: str) -> bool:
        path = workspace(candidate)
        return (
            path.exists()
            or path.is_symlink()
            or path.is_junction()
            or self.repository.thread_exists(candidate)
        )

    async def _new_thread_id(self) -> str:
        # Admission holds the lock until the ID is reserved in thread_admissions.
        for _ in range(16):
            candidate = _thread_candidate()
            if (
                candidate not in self.thread_admissions
                and candidate not in self.deleting
                and candidate not in self.compacting
                and candidate not in self.blocked
                and not await asyncio.to_thread(self._thread_taken, candidate)
            ):
                return candidate
        raise InteractionError("This conversation cannot accept a new run.")

    async def enqueue(
        self,
        *,
        key: str,
        fingerprint: str,
        thread_id: str | None,
        prepare: Callable[[str], dict[str, Any]],
        interactive: bool = True,
    ) -> dict[str, Any]:
        async with self.admission_lock:
            existing = self.admission_keys.get(key)
            if existing:
                if existing[0] != fingerprint:
                    raise InteractionError(
                        "The idempotency key was used for a different request."
                    )
                task = existing[1]
            else:
                thread_id = thread_id or await self._new_thread_id()
                if (
                    self.closing
                    or thread_id in self.compacting
                    or thread_id in self.deleting
                    or thread_id in self.blocked
                ):
                    raise InteractionError("This conversation cannot accept a new run.")
                lock = self.thread_locks.setdefault(thread_id, asyncio.Lock())
                task = asyncio.create_task(
                    self._enqueue(
                        key=key,
                        fingerprint=fingerprint,
                        thread_id=thread_id,
                        prepare=prepare,
                        interactive=interactive,
                        lock=lock,
                    )
                )
                self.admissions.add(task)
                self.admission_keys[key] = (fingerprint, task)
                self.thread_admissions.setdefault(thread_id, set()).add(task)

                def finished(done: asyncio.Task) -> None:
                    self.admissions.discard(done)
                    self.admission_keys.pop(key, None)
                    pending = self.thread_admissions[thread_id]
                    pending.discard(done)
                    if not pending:
                        self.thread_admissions.pop(thread_id, None)
                        self.thread_locks.pop(thread_id, None)
                    if not done.cancelled():
                        done.exception()

                task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _enqueue(
        self,
        *,
        key: str,
        fingerprint: str,
        thread_id: str,
        prepare: Callable[[str], dict[str, Any]],
        interactive: bool,
        lock: asyncio.Lock,
    ) -> dict[str, Any]:
        async with lock:
            previous = await self.lookup_key(key, fingerprint)
            if previous:
                return previous
            if self.closing or thread_id in self.deleting or thread_id in self.blocked:
                raise InteractionError("This conversation cannot accept a new run.")
            if len(self.queues.get(thread_id, ())) >= self.limits.max_queued_per_thread:
                raise InteractionError("The conversation queue is full.", 429)
            # Only this conversation waits for attachment preparation.
            submission = await asyncio.to_thread(prepare, thread_id)
            submission["interactive"] = interactive
            row = await asyncio.to_thread(
                self.repository.create,
                run_id=uuid4().hex,
                idempotency_key=key,
                fingerprint=fingerprint,
                thread_id=thread_id,
                status="queued",
                submission=submission,
            )
            run = ChatRun(row)
            self.runs[row["run_id"]] = run
            self.queues.setdefault(thread_id, deque()).append(row["run_id"])
            self._schedule()
            return self.describe(row)

    def _prune(self) -> None:
        cutoff = monotonic() - self.limits.terminal_retention_seconds
        for rid, run in list(self.runs.items()):
            if (
                run.finished_at is not None
                and run.finished_at < cutoff
                and not run.subscribers
            ):
                self.runs.pop(rid)
                self.broker.forget(rid)

    def _schedule(self) -> None:
        self._prune()
        if self.closing:
            return
        for tid, queue in list(self.queues.items()):
            if not queue:
                self.queues.pop(tid, None)
                continue
            if len(self.active) >= self.limits.max_active:
                break
            if (
                not queue
                or tid in self.active
                or tid in self.deleting
                or tid in self.blocked
            ):
                continue
            rid = queue.popleft()
            self.active[tid] = rid
            self.runs[rid].task = asyncio.create_task(self._execute(self.runs[rid]))

    def describe(self, row: ChatRunRecord) -> dict[str, Any]:
        rid = row["run_id"]
        run = self.runs.get(rid)
        submission = row["submission"]
        detail = row["detail"]
        return {
            "run_id": rid,
            "thread_id": row["thread_id"],
            "status": row["status"],
            "sequence": row["sequence"],
            "prompt": submission["prompt"],
            "message_id": submission["human_message"]["data"].get("id", ""),
            "selection_id": submission["selection_id"],
            "detail": localize_error(detail, submission["locale"]) if detail else None,
            "pending_inputs": self.broker.list_pending(rid),
            "last_event_id": run.sequence if run else 0,
            "resolved_attachments": submission.get("resolved_attachments", []),
            "requires_image_input": submission.get("requires_image_input", False),
            "attachment_count": submission.get("attachment_count", 0),
        }

    async def get(self, rid: str) -> dict[str, Any]:
        self._prune()
        row = (
            self.runs[rid].row
            if rid in self.runs
            else await asyncio.to_thread(self.repository.get, rid)
        )
        if row is None:
            raise InteractionError("Chat run not found.", 404)
        return self.describe(row)

    async def list(self, tid: str) -> list[dict[str, Any]]:
        rows = await asyncio.to_thread(self.repository.list, tid)
        self._prune()
        return [
            self.describe(
                self.runs[row["run_id"]].row if row["run_id"] in self.runs else row
            )
            for row in rows
        ]

    async def unstarted_history(self, tid: str) -> dict[str, Any] | None:
        rows = await asyncio.to_thread(self.repository.list, tid)
        if not rows:
            return None
        return self._unstarted_summary(tid, rows)

    @staticmethod
    def _unstarted_summary(tid: str, rows: Sequence[ChatRunRecord]) -> dict[str, Any]:
        latest = rows[-1]
        return {
            "thread_id": tid,
            "title": rows[0]["submission"]["prompt"][:40] or tid,
            "last_message_preview": latest["submission"]["prompt"][:80],
            "message_count": 0,
            "messages": [],
            "updated_at": latest["created_at"],
            "attachment_count": latest["submission"].get("attachment_count", 0),
            "requires_image_input": latest["submission"].get(
                "requires_image_input", False
            ),
        }

    async def unstarted_histories(self) -> list[dict[str, Any]]:
        rows = await asyncio.to_thread(self.repository.unstarted_rows)
        grouped: dict[str, list[ChatRunRecord]] = {}
        for row in rows:
            grouped.setdefault(row["thread_id"], []).append(row)
        return [self._unstarted_summary(tid, items) for tid, items in grouped.items()]

    async def _status(
        self, run: ChatRun, status: str, detail: str | None = None
    ) -> None:
        async with run.status_lock:
            if status in {"running", "waiting_input"}:
                status = (
                    "waiting_input"
                    if self.broker.list_pending(run.row["run_id"])
                    else "running"
                )
            run.row["status"] = status
            run.row["detail"] = detail
            write = asyncio.create_task(
                asyncio.to_thread(
                    self.repository.status,
                    run.row["run_id"],
                    status,
                    detail,
                    run.row["submission"] if status == "completed" else None,
                )
            )
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                await write
                raise
            await self.publish(
                run.row["run_id"], "run_status", {"status": status, "detail": detail}
            )

    async def publish(self, rid: str, event: str, data: dict[str, Any]) -> None:
        run = self.runs[rid]
        tool_id = data.get("tool_call_id")
        if event == "tool_progress" and (
            not isinstance(tool_id, str) or tool_id not in run.open_tools
        ):
            return
        if isinstance(tool_id, str):
            if event == "tool_progress":
                if tool_id in run.ended_tools:
                    return
                run.tool_analysis[tool_id] = data
            elif event == "tool_start":
                if tool_id in run.ended_tools or tool_id in run.open_tools:
                    return
                run.open_tools[tool_id] = data["tool_name"]
            elif event in {"tool_end", "tool_error"}:
                if tool_id in run.ended_tools:
                    return
                run.ended_tools.add(tool_id)
                run.open_tools.pop(tool_id, None)
        data = to_jsonable(data)
        run.sequence += 1
        data = {
            "thread_id": run.row["thread_id"],
            **data,
            "run_id": rid,
            "event_id": run.sequence,
        }
        item = {"event": event, "data": data}
        encoded = render_sse_event(event, data)
        size = len(encoded.encode())
        run.events.append((run.sequence, encoded, size))
        run.event_bytes += size
        while (
            len(run.events) > self.limits.replay_events
            or run.event_bytes > self.limits.replay_bytes
        ):
            run.event_bytes -= run.events.popleft()[2]
        # The snapshot stores the current display, not an unbounded token event log.
        if (
            event in {"token", "reasoning"}
            and run.projection
            and run.projection[-1]["event"] == event
        ):
            run.projection[-1]["data"]["content"] += data.get("content", "")
        elif event == "tool_progress":
            projection = []
            for previous in run.projection:
                if (
                    previous["event"] == event
                    and previous["data"].get("tool_call_id") == tool_id
                ):
                    # Retry deltas omit the last progress and phase message.
                    item = {"event": event, "data": {**previous["data"], **data}}
                else:
                    projection.append(previous)
            run.projection = [*projection, item]
        elif event not in {"input_required", "input_resolved", "run_status"}:
            run.projection.append(item)
        for queue in tuple(run.subscribers):
            if queue.full():
                run.subscribers.discard(queue)
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)
            else:
                queue.put_nowait(encoded)
        if event in {"input_required", "input_resolved"}:
            await self._status(run, "running")

    async def stream(self, rid: str, after: int = 0) -> AsyncGenerator[str, None]:
        current = await self.get(rid)
        run = self.runs.get(rid)
        if run is None:
            yield render_sse_event("snapshot", {**current, "events": [], "event_id": 0})
            return
        queue = asyncio.Queue(maxsize=self.limits.subscriber_events)
        # No await between capturing the watermark/history and subscribing.
        if (
            after == 0
            or (
                after < run.sequence
                and (not run.events or after < run.events[0][0] - 1)
            )
            or after > run.sequence
        ):
            initial = [
                render_sse_event(
                    "snapshot",
                    {**current, "events": run.projection, "event_id": run.sequence},
                )
            ]
        else:
            initial = [encoded for seq, encoded, _ in run.events if seq > after]
        run.subscribers.add(queue)
        try:
            for encoded in initial:
                yield encoded
            while not run.done.is_set() or not queue.empty():
                try:
                    encoded = await asyncio.wait_for(queue.get(), 15)
                except TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if encoded is None:
                    return
                yield encoded
        finally:
            run.subscribers.discard(queue)

    async def _selection(self, selection_id: int) -> ModelSelection:
        return await asyncio.to_thread(self._selection_sync, selection_id)

    def _selection_sync(self, selection_id: int) -> ModelSelection:
        with self.database.get_session_factory()() as session:
            selection = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(selection_id)
            if selection is None:
                raise ValueError(f"Model selection not found: {selection_id}")
            return selection

    async def compact(
        self, tid: str, request: CompactChatRequest, *, estimate_only: bool = False
    ) -> CompactChatResponse:
        """Reserve the conversation before reading the committed state. Never submit a run."""
        task = asyncio.current_task()
        assert task is not None
        async with self.admission_lock:
            if (
                self.closing
                or tid in self.deleting
                or tid in self.blocked
                or tid in self.compacting
                or tid in self.active
                or self.queues.get(tid)
                or self.thread_admissions.get(tid)
            ):
                raise InteractionError("Conversation is busy. Try again later.")
            if not estimate_only:
                self.compacting[tid] = task
        try:
            if self.model_call is None or self.model_call.compactor is None:
                raise InteractionError("Context compaction is disabled.", 409)
            try:
                selection = await self._selection(request.selection_id)
            except ValueError as exc:
                raise InteractionError(str(exc), 404) from exc
            if request.thinking_override:
                try:
                    selection = apply_thinking_override(
                        selection, request.thinking_override.model_dump()
                    )
                except ValueError as exc:
                    raise InteractionError("Invalid thinking override.", 422) from exc
            config = {"configurable": {"thread_id": tid}}
            snapshot = await self.agent.aget_state(config)
            if not snapshot.values:
                raise InteractionError("Chat history not found.", 404)
            if snapshot.next and not estimate_only:
                # Complete abandoned child exchanges after a process restart, without replay.
                await self._close_checkpoint(tid)
                snapshot = await self.agent.aget_state(config)
            state = cast(BaseAgentState, dict(snapshot.values))
            state["model"] = selection
            prepared, result = await self.model_call.prepare_request(
                state, thread_id=tid, manual=True, estimate_only=estimate_only
            )
            current = state.get("context_compaction")
            revision = (
                normalized_revision(current.get("revision"))
                if isinstance(current, dict)
                else 0
            )
            if task.cancelling():
                raise asyncio.CancelledError
            if result.auto_compacted_this_run:
                # Pin the exact parent, including the transaction-time head comparison.
                saved = result.build_snapshot()
                await self.agent.aupdate_state(
                    snapshot.config, {"context_compaction": saved}, as_node="model_call"
                )
                revision = saved.get("revision", revision)
            return CompactChatResponse(
                thread_id=tid,
                changed=result.auto_compacted_this_run,
                available_input_tokens=prepared.budget.available_input_tokens,
                trigger_input_tokens=prepared.budget.trigger_input_tokens,
                auto_compact_enabled=result.auto_compact_enabled,
                before_tokens=result.original_tokens,
                after_tokens=result.compacted_tokens,
                revision=revision,
            )
        except RuntimeError as exc:
            if str(exc) == "Stale context memory checkpoint.":
                raise InteractionError(
                    "Conversation is busy. Try again later."
                ) from exc
            raise
        finally:
            if not estimate_only:
                self.compacting.pop(tid, None)

    async def _close_checkpoint(self, tid: str, messages: Sequence = ()) -> None:
        config = {"configurable": {"thread_id": tid}}
        snapshot = await self.agent.aget_state(config, subgraphs=True)
        if not snapshot.next and not messages:
            return
        if not snapshot.values and not messages:
            return
        collected = list(snapshot.values.get("messages", []))
        checkpoint_states = [snapshot.values]
        # Supervisor has one nested model_call graph; its state may not yet be committed to the parent.
        for task in snapshot.tasks:
            child = getattr(task, "state", None)
            if child is not None and hasattr(child, "values"):
                collected = add_messages(collected, child.values.get("messages", []))
                checkpoint_states.append(child.values)
        collected = add_messages(collected, list(messages))
        answered = {
            msg.tool_call_id
            for msg in collected
            if isinstance(msg, ToolMessage) and msg.content != "[INTERRUPT_TOOL_CALLED]"
        }
        repairs = []
        for msg in collected:
            for call in getattr(msg, "tool_calls", []):
                if call["id"] not in answered:
                    placeholder = next(
                        (
                            m
                            for m in collected
                            if isinstance(m, ToolMessage)
                            and m.tool_call_id == call["id"]
                        ),
                        None,
                    )
                    repairs.append(
                        ToolMessage(
                            id=placeholder.id if placeholder else None,
                            tool_call_id=call["id"],
                            name=call["name"],
                            status="error",
                            content="Execution ended. The result is unknown; do not automatically repeat this operation.",
                        )
                    )
        collected = cast(list[BaseMessage], add_messages(collected, repairs))
        sidecar = None
        for state in reversed(checkpoint_states):
            candidate = state.get("context_compaction")
            if not isinstance(candidate, dict):
                continue
            count = candidate.get("source_message_count")
            origin = state.get("messages", [])
            if (
                type(count) is int
                and isinstance(origin, list)
                and (count > 0 or valid_empty_memory(candidate, tid))
                and count <= min(len(origin), len(collected))
                and origin[:count] == collected[:count]
            ):
                # Legacy sidecars remain opaque until a successful raw-history migration.
                if count and candidate.get("format_version") == FORMAT_VERSION:
                    registry = await asyncio.to_thread(
                        SourceRegistry, self.database, tid, collected
                    )
                    if registry.missing_file_grant:
                        continue
                    if registry.resources:
                        registry = await asyncio.to_thread(registry.for_request)
                    if read_snapshot(state, collected, registry, tid) is None:
                        continue
                sidecar = candidate
                break
        values = {
            "messages": collected,
            "context_compaction": sidecar,
            "context_compaction_error": None,
            "context_compaction_event_pending": False,
        }
        # Completing the parent node discards the interrupted child continuation.
        await self.agent.aupdate_state(
            snapshot.config if snapshot.values else config, values, as_node="model_call"
        )

    async def _execute(self, run: ChatRun) -> None:
        rid, tid = run.row["run_id"], run.row["thread_id"]
        sub = run.row["submission"]

        async def resolve_selection() -> ModelSelection:
            return apply_thinking_override(
                await self._selection(sub["selection_id"]), sub.get("thinking_override")
            )

        context = InteractionContext(
            self.broker,
            rid,
            tid,
            interactive=sub["interactive"],
            resolve_model=resolve_selection,
            locale=sub["locale"],
        )
        token = interaction_context.set(context)
        status, detail = "completed", None
        try:
            await self._status(run, "running")
            await self._close_checkpoint(tid)
            selection = await resolve_selection()

            def validate_files():
                with self.database.get_session_factory()() as session:
                    files = ChatFileService(
                        ChatFileRepository(session),
                        ChatThreadFileRepository(session),
                        upload_dir=self.config.chat_file_upload_dir,
                    )
                    for file_id in sub.get("file_ids", []):
                        files.get_file_detail(file_id, thread_id=tid)

            await asyncio.to_thread(validate_files)
            initial = messages_from_dict([sub["human_message"]])
            context.messages.extend(initial)
            await self.publish(rid, "thread", self.describe(run.row))
            final_state = None
            async for event in self.agent.astream_events(
                {"model": selection, "messages": initial},
                {
                    "configurable": {"thread_id": tid},
                    "recursion_limit": self.config.graph_recursion_limit,
                },
                version="v2",
                # The completion node must see a committed child checkpoint.
                **(
                    {"durability": "sync"}
                    if isinstance(self.agent, CompiledStateGraph)
                    else {}
                ),
            ):
                if "context_handoff" in (event.get("tags") or ()):
                    continue
                name, kind = event.get("name"), event.get("event")
                data = event.get("data") or {}
                if kind == "on_custom_event":
                    if name == "on_app_tool_start":
                        await self.publish(
                            rid,
                            "tool_start",
                            {
                                "tool_name": data["tool_name"],
                                "input": data.get("input"),
                                "tool_call_id": data["tool_call_id"],
                            },
                        )
                    elif name == "on_app_tool_end":
                        output = data.get("output")
                        tool_name = data["tool_name"]
                        summary = summarize_tool_output(
                            tool_name, output, locale=sub["locale"]
                        )
                        analysis = tool_name in ANALYSIS_TOOL_NAMES
                        web_tool = tool_name in SEARCH_RESULT_TOOL_NAMES
                        failed = getattr(output, "status", None) == "error" or (
                            (analysis or web_tool) and is_tool_output_error(output)
                        )
                        payload = {
                            "tool_name": tool_name,
                            "tool_call_id": data["tool_call_id"],
                        }
                        denied = getattr(output, "artifact", None)
                        denied = (
                            isinstance(denied, dict)
                            and denied.get("error") == "user_denied"
                        )
                        if (
                            denied
                            or not failed
                            or tool_name == "shell"
                            or analysis
                            or (web_tool and isinstance(summary, list))
                        ):
                            payload["output"] = summary
                        if failed:
                            if denied:
                                payload["detail"] = translate(
                                    "permissionDenied", sub["locale"]
                                )
                            elif tool_name in ATTACHMENT_TOOL_NAMES and isinstance(
                                summary, str
                            ):
                                payload["detail"] = summary
                            elif tool_name == "shell":
                                payload["detail"] = translate(
                                    "shellFailed", sub["locale"]
                                )
                            elif web_tool:
                                payload["detail"] = translate(
                                    "webToolFailed", sub["locale"]
                                )
                            elif (
                                analysis
                                and isinstance(summary, dict)
                                and summary.get("error")
                            ):
                                payload["detail"] = summary["error"]
                            else:
                                payload["detail"] = public_run_error(
                                    str(getattr(output, "content", output)),
                                    sub["locale"],
                                )
                        await self.publish(
                            rid, "tool_error" if failed else "tool_end", payload
                        )
                    elif name == "on_analysis_job_event":
                        await self.publish(rid, "tool_progress", data)
                    elif name == "on_tool_call_error":
                        await self.publish(
                            rid,
                            "tool_error",
                            {
                                "tool_call_id": data.get("tool_call_id"),
                                "tool_name": data.get("tool_name"),
                                "detail": public_run_error(
                                    str(data.get("error", "")), sub["locale"]
                                ),
                            },
                        )
                    elif name in {"on_context_compaction", "on_reasoning_done"}:
                        await self.publish(rid, name.removeprefix("on_"), data)
                elif kind in {"on_chat_model_stream", "on_llm_stream"}:
                    chunk = data.get("chunk")
                    text, reasoning = (
                        extract_chunk_text(chunk),
                        extract_chunk_reasoning(chunk),
                    )
                    if text:
                        await self.publish(rid, "token", {"content": text})
                    if reasoning:
                        await self.publish(rid, "reasoning", {"content": reasoning})
                output = extract_event_output(event)
                if output is not None:
                    final_state = output
            sub["final_result"] = extract_content(
                final_state.get("messages", []) if final_state else []
            )
            await self.publish(
                rid,
                "final",
                {
                    "content": extract_content(
                        final_state.get("messages", []) if final_state else []
                    )
                },
            )
        except asyncio.CancelledError:
            status = "cancelled"
        except Exception as error:
            logger.exception("Chat run {} failed in thread {}", rid, tid)
            status, detail = "failed", public_run_error(error, sub["locale"])
            await self.publish(rid, "error", {"detail": detail})
        finally:
            self.broker.cancel_run(rid)
            completed_tools = {
                message.tool_call_id: message
                for message in context.messages
                if isinstance(message, ToolMessage)
            }
            for tool_id, tool_name in tuple(run.open_tools.items()):
                completed = completed_tools.get(tool_id)
                succeeded = completed is not None and completed.status != "error"
                analysis = run.tool_analysis.get(tool_id)
                result = (
                    summarize_tool_output(tool_name, completed, locale=sub["locale"])
                    if completed is not None
                    else None
                )
                if result is None and analysis:
                    result = {
                        **{
                            key: analysis.get(key)
                            for key in ("resource_type", "resource_id", "job_id")
                        },
                        "status": "failed",
                        "error": localize_error(
                            "Analysis was cancelled.", sub["locale"]
                        ),
                    }
                final_payload: dict[str, Any] = {
                    "tool_call_id": tool_id,
                    "tool_name": tool_name,
                }
                if succeeded or (
                    result is not None
                    and (
                        tool_name in ANALYSIS_TOOL_NAMES
                        or tool_name == "shell"
                        or (
                            tool_name in SEARCH_RESULT_TOOL_NAMES
                            and isinstance(result, list)
                        )
                    )
                ):
                    final_payload["output"] = result
                if not succeeded:
                    final_payload["detail"] = (
                        translate("shellCancelled", sub["locale"])
                        if tool_name == "shell" and status == "cancelled"
                        else result
                        if tool_name in ATTACHMENT_TOOL_NAMES
                        and isinstance(result, str)
                        else result["error"]
                        if isinstance(result, dict) and result.get("error")
                        else localize_error(
                            "Execution ended; the tool result is unknown.",
                            sub["locale"],
                        )
                    )
                await self.publish(
                    rid, "tool_end" if succeeded else "tool_error", final_payload
                )
            try:
                if status != "completed":
                    await self._close_checkpoint(tid, context.messages)
            except Exception:
                logger.exception(
                    "Checkpoint finalization failed for run {} in thread {}", rid, tid
                )
                status, detail = (
                    "failed",
                    localize_error("Checkpoint finalization failed.", sub["locale"]),
                )
                self.blocked.add(tid)
                for queued in list(self.queues.get(tid, [])):
                    await self._finish_queued(queued, "failed", detail)
                self.queues.pop(tid, None)
            await self._status(run, status, detail)
            run.finished_at = monotonic()
            run.done.set()
            interaction_context.reset(token)
            self.active.pop(tid, None)
            self._schedule()
        if status == "cancelled":
            raise asyncio.CancelledError

    async def _finish_queued(
        self, rid: str, status: str = "cancelled", detail: str | None = None
    ) -> None:
        run = self.runs[rid]
        await self._status(run, status, detail)
        run.finished_at = monotonic()
        run.done.set()

    async def cancel(self, rid: str) -> dict[str, Any]:
        current = await self.get(rid)
        if current["status"] in TERMINAL:
            run = self.runs.get(rid)
            if run is not None and not run.done.is_set():
                if run.task is not None:
                    await asyncio.gather(run.task, return_exceptions=True)
                else:
                    await run.done.wait()
            return await self.get(rid)
        run = self.runs[rid]
        if run.task is not None:
            # Let a newly scheduled coroutine enter its cleanup scope before cancelling.
            if not run.cancel_requested:
                run.cancel_requested = True
                # Reject late decisions without cancelling the waiter twice.
                self.broker.closed.add(rid)
                await asyncio.sleep(0)
                run.task.cancel()
            await asyncio.gather(run.task, return_exceptions=True)
        else:
            self.queues[run.row["thread_id"]].remove(rid)
            await self._finish_queued(rid)
        return await self.get(rid)

    async def delete_thread(
        self, tid: str, cleanup: Callable[[], bool] | None = None
    ) -> bool:
        async with self.admission_lock:
            if tid in self.compacting:
                raise InteractionError("Conversation is busy. Try again later.")
            task = self.deletions.get(tid)
            if task is None:
                self.deleting.add(tid)
                pending = tuple(self.thread_admissions.get(tid, ()))
                task = asyncio.create_task(self._delete_thread(tid, pending, cleanup))
                self.deletions[tid] = task

                def finished(done: asyncio.Task) -> None:
                    self.deletions.pop(tid, None)
                    if not done.cancelled():
                        done.exception()

                task.add_done_callback(finished)
        return await asyncio.shield(task)

    async def _delete_thread(
        self,
        tid: str,
        pending: Sequence[asyncio.Task],
        cleanup: Callable[[], bool] | None,
    ) -> bool:
        # Already admitted preparations may have persisted files; drain before deleting.
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        existed = bool(await asyncio.to_thread(self.repository.list, tid))
        for rid in list(self.queues.get(tid, [])):
            await self.cancel(rid)
        if tid in self.active:
            await self.cancel(self.active[tid])
        if cleanup is not None:
            existed = await asyncio.to_thread(cleanup) or existed
        await asyncio.to_thread(self.repository.delete_thread, tid)
        for rid, run in list(self.runs.items()):
            if run.row["thread_id"] == tid:
                self.runs.pop(rid)
                self.broker.forget(rid)
        self.queues.pop(tid, None)
        self.blocked.discard(tid)
        self.deleting.discard(tid)
        return existed

    async def result(self, rid: str) -> Any:
        run = self.runs.get(rid)
        if run is not None:
            await run.done.wait()
            row = run.row
        else:
            row = await asyncio.to_thread(self.repository.get, rid)
        if row is None:
            raise InteractionError("Chat run not found.", 404)
        sub = row["submission"]
        if row["status"] != "completed":
            detail = row.get("detail") or (
                "Run was cancelled."
                if row["status"] == "cancelled"
                else "Chat execution failed. See server logs for details."
            )
            raise InteractionError(localize_error(detail, sub["locale"]), 502)
        if "final_result" in sub:
            return sub["final_result"]
        snapshot = await self.agent.aget_state(
            {"configurable": {"thread_id": row["thread_id"]}}
        )
        message_id = sub["human_message"]["data"].get("id")
        found = False
        content: Any = None
        for message in snapshot.values.get("messages", []):
            if getattr(message, "id", None) == message_id and message_id:
                found = True
                continue
            if not found:
                continue
            if getattr(message, "type", None) == "human":
                break
            if getattr(message, "type", None) in {"ai", "tool"}:
                content = extract_content([message])
        if content is None:
            raise InteractionError(
                "The result of this run is no longer available.", 409
            )
        return content

    async def shutdown(self) -> None:
        async with self.admission_lock:
            self.closing = True
        pending = tuple(self.compacting.values())
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if self.admissions:
            await asyncio.gather(*tuple(self.admissions), return_exceptions=True)
        if self.deletions:
            await asyncio.gather(
                *tuple(self.deletions.values()), return_exceptions=True
            )
        for rid, run in list(self.runs.items()):
            if not run.done.is_set():
                await self.cancel(rid)


__all__ = ["ChatRunManager", "apply_thinking_override"]
