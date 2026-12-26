"""One-shot approval between tool input validation and invocation."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from langchain_core.messages import ToolCall, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from pydantic_core import to_jsonable_python

from agent.interactions import InteractionContext, interaction_context
from schemas.chat_run import PermissionDecision, PermissionRequest
from utils.custom_events import adispatch_custom_event_safely


class PermissionProvider(Protocol):
    async def decide(
        self,
        context: InteractionContext,
        request: PermissionRequest,
        on_approve: Callable[[], None],
    ) -> PermissionDecision: ...


class ManualApprovalProvider:
    async def decide(
        self,
        context: InteractionContext,
        request: PermissionRequest,
        on_approve: Callable[[], None],
    ) -> PermissionDecision:
        answer = await context.broker.ask(
            context, request.model_dump(), on_approve=on_approve
        )
        return PermissionDecision.model_validate(answer)


async def invoke_protected(
    tool: BaseTool,
    call: ToolCall,
    config: RunnableConfig,
    provider: PermissionProvider = ManualApprovalProvider(),
) -> Any:
    context = interaction_context.get()
    call_id = call.get("id") or ""
    args = dict(call["args"])
    reason = args.pop("reason", None)
    visible: dict[str, Any] = {}

    def error(code: str) -> ToolMessage:
        return ToolMessage(
            name=tool.name,
            tool_call_id=call_id,
            status="error",
            content=json.dumps({"error": code}),
            artifact={**visible, "error": code},
        )

    if not call_id or not isinstance(reason, str) or not reason.strip():
        return error("invalid_arguments")
    meta = tool.metadata or {}
    shell = "shell_path" in meta
    directory: Path | None = None
    try:
        # Use LangChain's parser once, including aliases, defaults and injected IDs.
        parsed = tool._parse_input(args, call_id)
        if not isinstance(parsed, dict):
            return error("invalid_arguments")
        hidden = tool._injected_args_keys | {"runtime"}
        visible = to_jsonable_python(
            {k: v for k, v in parsed.items() if k not in hidden}
        )
        if shell:
            if not parsed["command"].strip():
                return error("invalid_arguments")
            if not meta["shell_path"]:
                return error("shell_unavailable")
            directory = Path(meta["workspace"]) / str(parsed["cwd"] or ".")
            resolved = directory.resolve()
            if resolved != Path(meta["workspace"]).resolve() and not resolved.is_dir():
                return error("invalid_cwd")
            parsed["cwd"] = visible["cwd"] = str(resolved)
            visible["shell"] = meta["shell_path"]
        request = PermissionRequest(
            tool_name=tool.name, reason=reason.strip(), parameters=visible
        )
    except (ValueError, TypeError, OSError):
        return error("invalid_arguments")

    if context is None or not context.interactive:
        return error("permission_unavailable")
    ticket = asyncio.Event() if shell else None
    queue = context.shell_queue

    def enqueue() -> None:
        # Capture order at decision time, before the broker awaits publication.
        if ticket is not None:
            queue.append(ticket)
            if len(queue) == 1:
                ticket.set()

    try:
        decision = await provider.decide(context, request, enqueue)
        if decision.decision == "deny":
            return error("user_denied")
        if ticket is not None:
            await ticket.wait()
            if directory is None or str(directory.resolve()) != parsed["cwd"]:
                return error("invalid_cwd")
        if context.run_id in context.broker.closed:
            raise asyncio.CancelledError
        await adispatch_custom_event_safely(
            "on_app_tool_start",
            {"tool_call_id": call_id, "tool_name": tool.name, "input": visible},
        )
        if context.run_id in context.broker.closed:
            raise asyncio.CancelledError
        # A per-call copy skips a second pass through stateful validators.
        executable = tool.model_copy(update={"args_schema": None})
        return await executable.ainvoke({**call, "args": parsed}, config)
    finally:
        if ticket is not None and ticket in queue:
            queue.remove(ticket)
            if queue:
                queue[0].set()


__all__ = ["ManualApprovalProvider", "PermissionProvider", "invoke_protected"]
