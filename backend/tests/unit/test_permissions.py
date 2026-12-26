import asyncio
from dataclasses import replace
from typing import Annotated

import pytest
from langchain_core.tools import tool
from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import AfterValidator, Field

from agent.compaction.token_counter import ApproximateTokenCounter
from agent.interactions import (
    InteractionBroker,
    InteractionContext,
    InteractionError,
    interaction_context,
)
from agent.nodes.wrappers import model_tool, requires_permission
from agent.permissions import invoke_protected


async def publish(*args):
    pass


def start(ctx, fn, args, key="call"):
    token = interaction_context.set(replace(ctx, tool_call_id=key))
    try:
        return asyncio.create_task(
            invoke_protected(
                fn, {"type": "tool_call", "args": args, "id": key, "name": fn.name}, {}
            )
        )
    finally:
        interaction_context.reset(token)


approve = {"type": "permission", "decision": "approve"}
deny = {"type": "permission", "decision": "deny"}


async def test_permission_schema_and_execution():
    calls = []
    defaults = iter([5, 6, 7])

    @requires_permission()
    @tool
    async def example(
        value: Annotated[int, AfterValidator(lambda n: n + 1)],
        count: int = Field(default_factory=lambda: next(defaults)),
    ):
        """Record a value."""
        calls.append((value, count))
        return "ok"

    spec = convert_to_openai_tool(model_tool(example))
    assert "reason" in spec["function"]["parameters"]["required"]
    assert ApproximateTokenCounter.tool_schemas([example]) == (spec,)
    assert ApproximateTokenCounter.tool_schemas([model_tool(example)]) == (spec,)
    assert "reason" not in example.args
    broker = InteractionBroker(publish)
    ctx = InteractionContext(broker, "run", "thread")
    for args in [
        {"value": 1},
        {"value": 1, "reason": " "},
        {"value": 1, "reason": 1},
        {"reason": "ok", "value": "bad"},
    ]:
        assert "invalid_arguments" in (await start(ctx, example, args)).content
    assert not calls and not broker.items
    defaults = iter([5, 6, 7])
    task = start(ctx, example, {"value": "7", "reason": "test"})
    await asyncio.sleep(0)
    (card,) = broker.list_pending("run")
    assert card["parameters"] == {"value": 8, "count": 5}
    assert not calls
    rid = card["request_id"]
    with pytest.raises(InteractionError):
        await broker.submit("other", rid, approve)
    with pytest.raises(InteractionError):
        await broker.submit("run", rid, {**approve, "value": 3})
    await broker.submit("run", rid, approve)
    await broker.submit("run", rid, approve)
    with pytest.raises(InteractionError):
        await broker.submit("run", rid, deny)
    await task
    assert calls == [(8, 5)]
    task = start(ctx, example, {"value": "7", "reason": "again"})
    await asyncio.sleep(0)
    broker.cancel_run("run")
    with pytest.raises(asyncio.CancelledError):
        await task
    assert calls == [(8, 5)]


def test_reason_collision():
    @tool
    def conflict(reason: str):
        """Existing argument."""

    with pytest.raises(ValueError, match="reason"):
        requires_permission()(conflict)


@pytest.mark.parametrize("cancel", [False, True])
async def test_approval_order(tmp_path, cancel):
    calls = []
    gate = asyncio.Event()

    @requires_permission()
    @tool
    async def shell(command: str, cwd: str | None = None):
        """Simulate a long command."""
        calls.append(command)
        await gate.wait()
        return "done"

    shell.metadata.update(shell_path="test", workspace=str(tmp_path))
    broker = InteractionBroker(publish)
    ctx = InteractionContext(broker, "run", "thread")
    tasks = [start(ctx, shell, {"command": k, "reason": "test"}, k) for k in "abc"]
    await asyncio.sleep(0)
    a, b, c = broker.list_pending("run")
    for card, decision in [(b, approve), (c, deny), (a, approve)]:
        await broker.submit("run", card["request_id"], decision)
    assert "user_denied" in (await tasks[2]).content
    async with asyncio.timeout(3):
        while not calls:
            await asyncio.sleep(0.01)
    assert calls == ["b"]
    if cancel:
        broker.cancel_run("run")
    gate.set()
    await tasks[1]
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await tasks[0]
    else:
        await tasks[0]
    assert calls == (["b"] if cancel else ["b", "a"])
    assert not ctx.shell_queue
