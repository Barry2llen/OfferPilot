"""Build a native Supervisor history from a frozen, controlled timeline.

Run from ``backend`` with ``uv run python -m tests.history_b.generate``. The
generator persists application resources and LangGraph checkpoints in a fresh
SQLite database and never calls an external model or search service.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

from fastapi.testclient import TestClient
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    message_to_dict,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool
from sqlalchemy import select

from agent.agents.supervisor.agent import SupervisorAgent
from agent.agents.supervisor.state import State as SupervisorState
from agent.agents.supervisor.tool import get_analysis_tools_for_supervisor
from agent.checkpointers import DatabaseCheckpointer
from agent.interactions import (
    InteractionBroker,
    InteractionContext,
    interaction_context,
)
from agent.tools.query import query
from db.engine import AsyncDatabaseManager, DatabaseManager
from db.models import JobDescriptionAnalysisORM
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from db.repositories.checkpoint_repository import CheckpointRepository
from main import create_app
from schemas.config import Config, ContextCompactionConfig, SQLiteDatabaseConfig
from schemas.job_description import JdSalary, JobDescription
from schemas.model_selection import ModelSelection
from services.chat_file_service import ChatFileService, UploadedChatFile
from services.model_capacity_service import ModelCapacityService
from tests.unit.test_context_compaction_integration import (
    _read_selected_model,
    _save_capacity_models,
)

DEFAULT_CONTEXT_WINDOW = 2_000_000
DEFAULT_THREAD_ID = "history-b"


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    user: str
    answer: str
    files: tuple[dict[str, str], ...] = ()
    search: dict[str, Any] | None = None
    decision: dict[str, Any] | None = None
    jd: str | None = None
    jd_meta: dict[str, Any] | None = None


@dataclass(frozen=True, slots=True)
class RecoveryReport:
    thread_id: str
    checkpoint_id: str
    message_count: int
    attachment_count: int
    analysis_count: int
    jsonl_matches: bool


class TimelineFormatError(ValueError):
    """Raised when the timeline does not match the documented JSON shape."""


class _ActionController:
    def __init__(self, turns: Sequence[HistoryTurn]) -> None:
        self.turns = turns
        self.turn_index = -1
        self.turn: HistoryTurn | None = None
        self.actions: list[tuple[str, dict[str, Any]]] = []
        self.action_cursor = 0
        self.model_calls = 0

    def begin_turn(self, index: int, turn: HistoryTurn) -> None:
        self.turn_index = index
        self.turn = turn
        self.action_cursor = 0
        self.actions = _build_actions(turn, index)
        self.model_calls = 0

    def next_action(self) -> tuple[str, dict[str, Any]] | None:
        if self.action_cursor >= len(self.actions):
            return None
        action = self.actions[self.action_cursor]
        self.action_cursor += 1
        return action


class _ScriptedChatModel:
    """Controlled model responses while leaving SupervisorAgent tool routing real."""

    def __init__(self, controller: _ActionController) -> None:
        self._controller = controller
        self._tools: Sequence[BaseTool] = ()

    def bind_tools(self, tools: Sequence[BaseTool]) -> _ScriptedChatModel:
        self._tools = tools
        return self

    async def ainvoke(self, _messages: Any) -> AIMessage:
        self._controller.model_calls += 1
        action = self._controller.next_action()
        if action is None:
            assert self._controller.turn is not None
            return AIMessage(content=self._controller.turn.answer)

        name, args = action
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": name,
                    "args": args,
                    "id": f"history-{self._controller.turn_index:04d}-{self._controller.action_cursor:02d}",
                    "type": "tool_call",
                }
            ],
        )


class _AutoAnswerBroker(InteractionBroker):
    """Resolve native query-tool requests from the timeline's scripted choice."""

    def __init__(self, turn: HistoryTurn) -> None:
        async def publish(*_args: Any, **_kwargs: Any) -> None:
            return None

        super().__init__(publish)
        self._turn = turn
        self.requests: list[dict[str, Any]] = []

    async def ask(self, context: InteractionContext, request: Any) -> dict[str, Any]:
        del context
        data = dict(request)
        self.requests.append(data)
        decision = self._turn.decision
        if decision is None:
            raise RuntimeError("The controlled model requested an unspecified query.")
        selected = decision["selected"]
        options = data.get("options", [])
        if not isinstance(selected, int) or selected < 0 or selected >= len(options):
            raise TimelineFormatError("decision.selected is outside its labels list")
        answer: dict[str, Any] = {
            "selected_option_ids": [options[selected]["id"]],
            "free_text": None,
            "note": decision.get("note"),
        }
        return answer


def _build_actions(
    turn: HistoryTurn, turn_index: int
) -> list[tuple[str, dict[str, Any]]]:
    actions: list[tuple[str, dict[str, Any]]] = []
    if turn.search is not None:
        actions.append(("web_search", {"query": turn.search["query"]}))
    if turn.decision is not None:
        decision = turn.decision
        options = [
            {
                "id": f"choice-{turn_index}-{index}",
                "label": label,
                "description": f"选择「{label}」。",
            }
            for index, label in enumerate(decision["labels"])
        ]
        actions.append(
            (
                "query",
                {
                    "question": decision["question"],
                    "selection_mode": "single",
                    "options": options,
                },
            )
        )
    if turn.jd is not None:
        actions.append(("analyze_job_description", {"jd_text": turn.jd}))
    return actions


def _parse_turn(value: object, index: int) -> HistoryTurn:
    if not isinstance(value, dict):
        raise TimelineFormatError(f"turns[{index}] must be an object")
    user = value.get("user")
    answer = value.get("answer")
    if not isinstance(user, str) or not isinstance(answer, str):
        raise TimelineFormatError(
            f"turns[{index}] must contain string user and answer fields"
        )

    files_value = value.get("files", [])
    if not isinstance(files_value, list):
        raise TimelineFormatError(f"turns[{index}].files must be a list")
    files: list[dict[str, str]] = []
    for file_index, file_value in enumerate(files_value):
        if not isinstance(file_value, dict):
            raise TimelineFormatError(
                f"turns[{index}].files[{file_index}] must be an object"
            )
        name, text = file_value.get("name"), file_value.get("text")
        if not isinstance(name, str) or not name.strip() or not isinstance(text, str):
            raise TimelineFormatError(
                f"turns[{index}].files[{file_index}] needs non-empty name and string text"
            )
        files.append({"name": name, "text": text})

    search = value.get("search")
    if search is not None:
        if not isinstance(search, dict) or not isinstance(search.get("query"), str):
            raise TimelineFormatError(f"turns[{index}].search needs a string query")
        results = search.get("results")
        if not isinstance(results, list):
            raise TimelineFormatError(f"turns[{index}].search.results must be a list")
        for result_index, result in enumerate(results):
            if not isinstance(result, dict) or any(
                not isinstance(result.get(field), str)
                for field in ("title", "url", "text")
            ):
                raise TimelineFormatError(
                    f"turns[{index}].search.results[{result_index}] needs title, url and text strings"
                )

    decision = value.get("decision")
    if decision is not None:
        if not isinstance(decision, dict):
            raise TimelineFormatError(f"turns[{index}].decision must be an object")
        labels = decision.get("labels")
        if (
            not isinstance(decision.get("question"), str)
            or not isinstance(labels, list)
            or len(labels) < 2
            or any(not isinstance(label, str) or not label.strip() for label in labels)
            or type(decision.get("selected")) is not int
            or not 0 <= decision["selected"] < len(labels)
            or not isinstance(decision.get("note", ""), str)
        ):
            raise TimelineFormatError(
                f"turns[{index}].decision requires question, two labels, selected index and optional note"
            )

    jd = value.get("jd")
    if jd is not None and not isinstance(jd, str):
        raise TimelineFormatError(f"turns[{index}].jd must be a string")
    if jd and jd not in user:
        raise TimelineFormatError(f"turns[{index}].jd must appear in the user message")
    jd_meta = value.get("jd_meta")
    if jd and jd_meta is None:
        raise TimelineFormatError(f"turns[{index}].jd requires jd_meta")
    if jd_meta is not None:
        if (
            not jd
            or not isinstance(jd_meta, dict)
            or any(
                not isinstance(jd_meta.get(field), str) or not jd_meta[field].strip()
                for field in ("company", "role", "city")
            )
            or type(jd_meta.get("base")) not in (int, float)
            or jd_meta["base"] <= 0
        ):
            raise TimelineFormatError(
                f"turns[{index}].jd_meta requires company, role, city and positive base (k/month)"
            )
    return HistoryTurn(
        user=user,
        answer=answer,
        files=tuple(files),
        search=cast(dict[str, Any] | None, search),
        decision=cast(dict[str, Any] | None, decision),
        jd=jd,
        jd_meta=cast(dict[str, Any] | None, jd_meta),
    )


def load_timeline(path: str | Path, *, limit: int | None = None) -> list[HistoryTurn]:
    """Load and validate a timeline, optionally selecting its first N turns."""
    timeline_path = Path(path)
    try:
        payload = json.loads(timeline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise TimelineFormatError(
            f"Could not read timeline {timeline_path}: {error}"
        ) from error
    if not isinstance(payload, dict) or not isinstance(payload.get("turns"), list):
        raise TimelineFormatError("Timeline root must contain a turns array")
    turns = [
        _parse_turn(value, index + 1) for index, value in enumerate(payload["turns"])
    ]
    if limit is not None:
        if limit < 1 or limit > len(turns):
            raise TimelineFormatError(f"--limit must be between 1 and {len(turns)}")
        turns = turns[:limit]
    if not turns:
        raise TimelineFormatError("Timeline must contain at least one turn")
    return turns


def _frozen_search_tool(active: dict[str, HistoryTurn | None]) -> BaseTool:
    @tool("web_search")
    async def web_search(query: str) -> str:
        """Return the current turn's frozen synthetic search results."""
        del query
        turn = active["turn"]
        if turn is None or turn.search is None:
            raise RuntimeError("No frozen search results are active for this turn.")
        result_items = [
            {"rank": rank, **result}
            for rank, result in enumerate(turn.search["results"], start=1)
        ]
        return json.dumps(
            {"query": turn.search["query"], "results": result_items},
            ensure_ascii=False,
        )

    return web_search


def _mock_jd_workflow(controller: _ActionController) -> type:
    class FrozenJdWorkflow:
        def __init__(
            self, config: Config | None = None, *, context_budget_policy: object = None
        ) -> None:
            self.config = config

        async def astream_events(
            self,
            _selection: ModelSelection,
            *,
            jd_text: str | None = None,
            source_url: str | None = None,
            images: list[str] | None = None,
            handlers: dict[str, Callable[..., Any]] | None = None,
        ) -> JobDescription:
            del images, handlers
            # The external analysis model boundary is controlled, while the real
            # job manager, repository, service and artifact serialization run.
            turn = controller.turn
            if turn is None or jd_text != turn.jd:
                raise RuntimeError(
                    "The analysis source does not match the active turn."
                )
            meta = turn.jd_meta or {}
            salary = re.search(
                r"\d+(?:\.\d+)?\s*[-–—~至到]\s*\d+(?:\.\d+)?\s*[kK]",
                jd_text or "",
            )
            base = meta.get("base")
            return JobDescription(
                raw_text=jd_text or source_url or "",
                source_url=source_url,
                company_name=meta.get("company"),
                company_industry=meta.get("domain"),
                job_title=meta.get("role", ""),
                primary_location=meta.get("city"),
                locations=[meta["city"]] if meta.get("city") else [],
                salary=JdSalary(
                    raw=salary.group(0) if salary else "",
                    min_monthly=base,
                    max_monthly=base + 5,
                    currency="CNY",
                )
                if base is not None
                else None,
            )

    return FrozenJdWorkflow


def _prepare_human_message(
    *,
    database: DatabaseManager,
    upload_dir: str | Path,
    selection: ModelSelection,
    thread_id: str,
    turn: HistoryTurn,
    turn_index: int,
) -> HumanMessage:
    if not turn.files:
        return HumanMessage(content=turn.user, id=f"history-user-{turn_index:06d}")

    with database.session_scope() as session:
        service = ChatFileService(
            ChatFileRepository(session),
            ChatThreadFileRepository(session),
            upload_dir,
        )
        prepared = service.prepare_prompt(
            thread_id=thread_id,
            selection=selection,
            prompt=turn.user,
            file_ids=[],
            uploaded_files=[
                UploadedChatFile(
                    file["name"], "text/plain", file["text"].encode("utf-8")
                )
                for file in turn.files
            ],
        )
        return prepared.human_message.model_copy(
            update={"id": f"history-user-{turn_index:06d}"}
        )


def recovery_config(thread_id: str, checkpoint_id: str | None = None) -> RunnableConfig:
    """Return the graph config for the current head or a selected saved prefix."""
    configurable: dict[str, str] = {"thread_id": thread_id}
    if checkpoint_id is not None:
        configurable["checkpoint_id"] = checkpoint_id
    return {"configurable": configurable}


async def verify_recovery(
    database_path: str | Path,
    *,
    thread_id: str,
    checkpoint_id: str | None = None,
    expected_message_count: int | None = None,
    messages_jsonl: str | Path | None = None,
) -> RecoveryReport:
    """Reopen a generated DB and verify native history, grants and JD resources."""
    database_config = SQLiteDatabaseConfig(path=str(Path(database_path).resolve()))
    sync_database = DatabaseManager(database_config)
    async_database = AsyncDatabaseManager(database_config)
    checkpointer = DatabaseCheckpointer(sync_database, async_database)
    config = recovery_config(thread_id, checkpoint_id)
    try:
        saved = checkpointer.get_tuple(config)
        if saved is None:
            raise RuntimeError(f"No checkpoint found for thread {thread_id!r}")
        messages = saved.checkpoint.get("channel_values", {}).get("messages", [])
        if not isinstance(messages, list):
            raise RuntimeError("Saved checkpoint has no native messages list")
        actual_checkpoint_id = str(
            saved.config.get("configurable", {}).get("checkpoint_id")
        )
        if checkpoint_id is not None and actual_checkpoint_id != checkpoint_id:
            raise RuntimeError("The requested checkpoint could not be restored")
        if (
            expected_message_count is not None
            and len(messages) != expected_message_count
        ):
            raise RuntimeError(
                f"Expected {expected_message_count} messages, found {len(messages)}"
            )

        # Rebuild the graph against the reopened saver, so the same public
        # restoration path used for a later turn is exercised as well.
        graph = SupervisorAgent(
            config=Config(context_compaction=ContextCompactionConfig(enabled=False)),
            checkpointer=checkpointer,
        ).get_agent()
        snapshot = await graph.aget_state(config)
        if snapshot.values.get("messages") != messages:
            raise RuntimeError("SupervisorAgent could not restore the saved messages")

        expected_jsonl = [message_to_dict(message) for message in messages]
        jsonl_matches = True
        if messages_jsonl is not None:
            records = [
                json.loads(line)
                for line in Path(messages_jsonl)
                .read_text(encoding="utf-8")
                .splitlines()
            ]
            jsonl_matches = records == expected_jsonl
            if not jsonl_matches:
                raise RuntimeError(
                    "messages.jsonl does not match the restored checkpoint"
                )

        attachment_refs: list[tuple[str, str]] = []
        analysis_ids: set[int] = set()
        for message in messages:
            kwargs = getattr(message, "additional_kwargs", {})
            if isinstance(kwargs, dict):
                refs = kwargs.get("attachments")
                if isinstance(refs, list):
                    attachment_refs.extend(
                        (str(ref.get("file_id")), str(ref.get("original_filename", "")))
                        for ref in refs
                        if isinstance(ref, dict) and ref.get("file_id")
                    )
            artifact = getattr(message, "artifact", None)
            if (
                getattr(message, "type", None) == "tool"
                and getattr(message, "name", None) == "analyze_job_description"
                and isinstance(artifact, dict)
                and isinstance(artifact.get("resource_id"), int)
            ):
                analysis_ids.add(artifact["resource_id"])

        with sync_database.session_scope() as session:
            file_repository = ChatFileRepository(session)
            thread_file_repository = ChatThreadFileRepository(session)
            for file_id, filename in attachment_refs:
                record = file_repository.get_by_id(file_id)
                grant = thread_file_repository.get(thread_id, file_id)
                if record is None or grant is None:
                    raise RuntimeError(
                        f"Attachment {file_id!r} has no stored thread grant"
                    )
                stored_path = Path(record.storage_path)
                if not stored_path.is_absolute():
                    stored_path = Path.cwd() / stored_path
                if not stored_path.is_file() or record.original_filename != filename:
                    raise RuntimeError(
                        f"Attachment {file_id!r} is not recoverable from storage"
                    )

            if analysis_ids:
                rows = session.execute(
                    select(
                        JobDescriptionAnalysisORM.id, JobDescriptionAnalysisORM.status
                    ).where(JobDescriptionAnalysisORM.id.in_(analysis_ids))
                ).all()
                if {row.id for row in rows} != analysis_ids or any(
                    row.status != "parsed" for row in rows
                ):
                    raise RuntimeError(
                        "A job-description analysis artifact was not persisted"
                    )

        return RecoveryReport(
            thread_id=thread_id,
            checkpoint_id=actual_checkpoint_id,
            message_count=len(messages),
            attachment_count=len(attachment_refs),
            analysis_count=len(analysis_ids),
            jsonl_matches=jsonl_matches,
        )
    finally:
        sync_database.dispose()
        await async_database.dispose()


async def generate_history(
    timeline_path: str | Path,
    output_dir: str | Path,
    *,
    limit: int | None = None,
    thread_id: str = DEFAULT_THREAD_ID,
    context_window: int = DEFAULT_CONTEXT_WINDOW,
) -> dict[str, Any]:
    """Generate one native, recoverable Supervisor timeline into a fresh folder."""
    turns = load_timeline(timeline_path, limit=limit)
    destination = Path(output_dir).resolve()
    if destination.exists() and any(destination.iterdir()):
        raise FileExistsError(f"Output directory is not empty: {destination}")
    destination.mkdir(parents=True, exist_ok=True)
    database_path = destination / "history.sqlite3"
    messages_path = destination / "messages.jsonl"
    manifest_path = destination / "manifest.json"
    file_dir = destination / "chat-files"

    config = Config(
        database=SQLiteDatabaseConfig(path=str(database_path)),
        resume_upload_dir=str(destination / "resumes"),
        chat_file_upload_dir=str(file_dir),
        context_compaction=ContextCompactionConfig(
            enabled=False,
            default_max_context_tokens=context_window,
            reserved_output_tokens=20_000,
            safety_margin_tokens=1_000,
        ),
        graph_recursion_limit=max(100, len(turns) * 8),
    )
    controller = _ActionController(turns)
    active_search: dict[str, HistoryTurn | None] = {"turn": None}
    scripted_model = _ScriptedChatModel(controller)
    current_messages: list[BaseMessage] = []
    saved_turns: list[dict[str, Any]] = []
    selected_model_id = 0
    resolved_capacity: dict[str, int | None] = {}

    def write_manifest(*, complete: bool) -> None:
        payload = {
            "format_version": 1,
            "source_timeline": str(Path(timeline_path).resolve()),
            "output_database": str(database_path),
            "messages_jsonl": str(messages_path),
            "thread_id": thread_id,
            "selection_id": selected_model_id,
            "turn_count": len(saved_turns),
            "message_count": len(current_messages),
            "complete": complete,
            "context_compaction_enabled": False,
            "capacity": resolved_capacity,
            "generated_at": datetime.now(UTC).isoformat(),
            "turns": saved_turns,
            "recovery": {
                "config": {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_id": "<select a recorded turns[].checkpoint_id>",
                    }
                },
                "python": (
                    "snapshot = await graph.aget_state(config); "
                    "messages = snapshot.values['messages']"
                ),
                "note": "Use one recorded checkpoint_id on the same thread; do not remove historical messages or file grants.",
            },
        }
        manifest_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    async def no_mcp_search_tools() -> list[BaseTool]:
        return []

    async def run_in_app() -> None:
        nonlocal selected_model_id, current_messages
        app = create_app(config)
        with TestClient(app) as client:
            model_id, _ = _save_capacity_models(client, context_window, context_window)
            selected_model_id = model_id
            database = app.state.database
            model = _read_selected_model(database, model_id)
            capacity = ModelCapacityService(config.context_compaction).resolve(model)
            resolved_window = capacity.limits.context_window_tokens
            if resolved_window != context_window:
                raise RuntimeError(
                    f"Requested context window {context_window}, resolved {resolved_window}"
                )
            resolved_capacity.update(
                requested_context_window=context_window,
                resolved_context_window=resolved_window,
                max_input_tokens=capacity.limits.max_input_tokens,
                available_input_tokens=capacity.input_budget(
                    config.context_compaction.reserved_output_tokens,
                    config.context_compaction.safety_margin_tokens,
                ),
            )
            analysis_tools = get_analysis_tools_for_supervisor(
                app.state.analysis_service
            )
            supervisor = SupervisorAgent(
                config=config,
                checkpointer=app.state.checkpointer,
                context_database=database,
                tools=[_frozen_search_tool(active_search), query, *analysis_tools],
            )
            graph = supervisor.get_agent()
            run_config = recovery_config(thread_id)
            output_cursor = 0

            with messages_path.open("w", encoding="utf-8", newline="\n") as output:
                for turn_index, turn in enumerate(turns, start=1):
                    controller.begin_turn(turn_index, turn)
                    active_search["turn"] = turn
                    human_message = _prepare_human_message(
                        database=database,
                        upload_dir=file_dir,
                        selection=model,
                        thread_id=thread_id,
                        turn=turn,
                        turn_index=turn_index,
                    )
                    broker = _AutoAnswerBroker(turn)
                    interaction = InteractionContext(
                        broker,
                        run_id=f"history-b-{turn_index}",
                        thread_id=thread_id,
                        interactive=True,
                    )
                    token = interaction_context.set(interaction)
                    try:
                        invocation: SupervisorState = {"messages": [human_message]}
                        if turn_index == 1:
                            invocation["model"] = model
                        result = await graph.ainvoke(
                            invocation,
                            run_config,
                            durability="exit",
                        )
                    finally:
                        interaction_context.reset(token)
                        active_search["turn"] = None

                    current_messages = list(result.get("messages", []))
                    if (
                        not current_messages
                        or current_messages[-1].content != turn.answer
                    ):
                        raise RuntimeError(
                            f"Turn {turn_index} did not end with its scripted answer"
                        )
                    new_messages = current_messages[output_cursor:]
                    for message in new_messages:
                        if (
                            isinstance(message, ToolMessage)
                            and message.status != "success"
                        ):
                            raise RuntimeError(
                                f"Turn {turn_index}: tool {message.name!r} failed: {message.content}"
                            )
                    for message in new_messages:
                        output.write(
                            json.dumps(message_to_dict(message), ensure_ascii=False)
                            + "\n"
                        )
                    output.flush()
                    output_cursor = len(current_messages)

                    with database.session_scope() as session:
                        checkpoint = CheckpointRepository(session).get_checkpoint(
                            thread_id, ""
                        )
                        if checkpoint is None:
                            raise RuntimeError(
                                "SupervisorAgent did not persist a checkpoint"
                            )
                        checkpoint_id = checkpoint.checkpoint_id
                    if broker.requests:
                        query_status = "answered"
                    else:
                        query_status = None
                    analyses = [
                        message.artifact.get("resource_id")
                        for message in new_messages
                        if isinstance(message, ToolMessage)
                        and message.name == "analyze_job_description"
                        and isinstance(message.artifact, dict)
                    ]
                    attachment_refs = [
                        ref
                        for ref in human_message.additional_kwargs.get(
                            "attachments", []
                        )
                        if isinstance(ref, dict)
                    ]
                    saved_turns.append(
                        {
                            "turn": turn_index,
                            "checkpoint_id": checkpoint_id,
                            "message_count": len(current_messages),
                            "first_new_message": len(current_messages)
                            - len(new_messages),
                            "new_message_count": len(new_messages),
                            "model_call_count": controller.model_calls,
                            "tool_calls": [
                                call["name"]
                                for message in new_messages
                                for call in getattr(message, "tool_calls", [])
                            ],
                            "query_status": query_status,
                            "analysis_ids": analyses,
                            "attachment_ids": [
                                ref.get("file_id") for ref in attachment_refs
                            ],
                        }
                    )
                    write_manifest(complete=False)

            write_manifest(complete=True)

    with ExitStack() as stack:
        stack.enter_context(
            patch(
                "agent.graphs.model_call.load_chat_model",
                lambda *_a, **_k: scripted_model,
            )
        )
        stack.enter_context(
            patch(
                "services.jd_analysis_jobs.JdAnalysisWorkflow",
                _mock_jd_workflow(controller),
            )
        )
        stack.enter_context(
            patch("agent.mcps.web_search.get_web_search_mcp_tools", no_mcp_search_tools)
        )
        await run_in_app()

    latest = saved_turns[-1]
    report = await verify_recovery(
        database_path,
        thread_id=thread_id,
        checkpoint_id=latest["checkpoint_id"],
        expected_message_count=latest["message_count"],
        messages_jsonl=messages_path,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["recovery_validation"] = {
        "checkpoint_id": report.checkpoint_id,
        "message_count": report.message_count,
        "attachment_count": report.attachment_count,
        "analysis_count": report.analysis_count,
        "jsonl_matches": report.jsonl_matches,
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return manifest


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--timeline",
        type=Path,
        default=Path("dev/history-b/timeline.json"),
        help="Source timeline JSON with a top-level turns array.",
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--thread-id", default=DEFAULT_THREAD_ID)
    parser.add_argument(
        "--limit", type=int, help="Replay only the first N complete turns."
    )
    parser.add_argument("--context-window", type=int, default=DEFAULT_CONTEXT_WINDOW)
    return parser


def main() -> None:
    args = _build_parser().parse_args()
    manifest = asyncio.run(
        generate_history(
            args.timeline,
            args.output_dir,
            limit=args.limit,
            thread_id=args.thread_id,
            context_window=args.context_window,
        )
    )
    print(
        json.dumps(
            {
                "complete": manifest["complete"],
                "turn_count": manifest["turn_count"],
                "message_count": manifest["message_count"],
                "database": manifest["output_database"],
                "manifest": str(Path(args.output_dir).resolve() / "manifest.json"),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()


__all__ = [
    "DEFAULT_CONTEXT_WINDOW",
    "DEFAULT_THREAD_ID",
    "HistoryTurn",
    "RecoveryReport",
    "TimelineFormatError",
    "generate_history",
    "load_timeline",
    "recovery_config",
    "verify_recovery",
]
