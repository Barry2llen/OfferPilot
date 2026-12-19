from __future__ import annotations

from collections.abc import Sequence

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)

from .errors import ContextCompactionError
from .retrieval import effective_tool_args
from .sources import RETRIEVAL_NAMES, encode, fingerprint

_INVALID_EXCHANGE = "Invalid tool exchange"


def tool_call_names(message: AIMessage) -> dict[str, str]:
    if message.invalid_tool_calls:
        raise ContextCompactionError(f"{_INVALID_EXCHANGE}: malformed tool call.")
    calls: dict[str, str] = {}
    for call in message.tool_calls:
        call_id = call.get("id")
        if not call_id or not call_id.strip() or call_id in calls:
            raise ContextCompactionError(
                f"{_INVALID_EXCHANGE}: missing or duplicate call ID."
            )
        calls[call_id] = call["name"]
    return calls


def message_groups(messages: Sequence[BaseMessage]) -> list[range]:
    """Group complete exchanges atomically and reject ambiguous provider history."""
    groups: list[range] = []
    index = 0
    while index < len(messages):
        message = messages[index]
        end = index + 1
        if isinstance(message, ToolMessage):
            raise ContextCompactionError(f"{_INVALID_EXCHANGE}: orphan tool result.")
        if isinstance(message, AIMessage):
            calls = tool_call_names(message)
            if calls:
                unanswered = dict(calls)
                while end < len(messages) and isinstance(
                    result := messages[end], ToolMessage
                ):
                    tool_name = unanswered.pop(result.tool_call_id, None)
                    if tool_name is None or (result.name and result.name != tool_name):
                        raise ContextCompactionError(
                            f"{_INVALID_EXCHANGE}: unmatched or duplicate tool result."
                        )
                    if result.content == "[INTERRUPT_TOOL_CALLED]":
                        raise ContextCompactionError(
                            f"{_INVALID_EXCHANGE}: unfinished tool call."
                        )
                    end += 1
                if unanswered:
                    raise ContextCompactionError(
                        f"{_INVALID_EXCHANGE}: unfinished tool call."
                    )
        groups.append(range(index, end))
        index = end
    return groups


def check_progress(messages: Sequence[BaseMessage], *, refill: bool = False) -> None:
    """Three repeated exchanges or short cycles, reset by new user work.

    Ignore generated call IDs and normalize omitted retrieval defaults.
    Distinct searches can return identical empty pages or errors.
    """
    recent = []
    outputs = {}
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, ToolMessage):
            outputs[message.tool_call_id] = message.content
        elif isinstance(message, AIMessage) and message.tool_calls:
            if not refill and any(
                call["name"] not in RETRIEVAL_NAMES for call in message.tool_calls
            ):
                break
            exchange = [
                (
                    call["name"],
                    effective_tool_args(call["name"], call["args"]),
                    outputs.get(call.get("id") or ""),
                )
                for call in message.tool_calls
            ]
            recent.append(fingerprint(encode(exchange)))
            outputs.clear()
            if len(recent) == 12:
                break
    for size in range(1, len(recent) // 3 + 1):
        if recent[:size] * 3 == recent[: size * 3]:
            raise ContextCompactionError("Repeated retrieval without progress.")


__all__ = ["message_groups", "tool_call_names", "check_progress"]
