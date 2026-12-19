from __future__ import annotations

import json
from collections.abc import Sequence

import pytest
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)

from agent.agents.supervisor.agent import SupervisorAgent
from agent.base import BaseAgentState, ContextCompactionSnapshot, GraphRuntime
from agent.compaction import (
    CompactedMessage,
    CompactionContext,
    CompactionRequest,
    ContextBudget,
    ContextCompactionError,
    HistoricalAttachmentCompactor,
    MessageRef,
    PipelineCompactor,
    ToolResultCompactor,
    build_supervisor_compactor,
    model_messages_for_state,
)
from agent.compaction.protection import message_groups
from agent.compaction.protocols import ToolSchema
from agent.compaction.token_counter import ApproximateTokenCounter
from agent.graphs.model_call import ModelCallGraph
from schemas.config import Config, ContextCompactionConfig
from schemas.model_provider import ModelProvider
from schemas.model_selection import ModelSelection


class CharacterTokenCounter:
    async def acount(
        self,
        *,
        system_prompts: Sequence[BaseMessage],
        messages: Sequence[BaseMessage],
        tools: Sequence[ToolSchema],
    ) -> int:
        return sum(
            len(str(message.content)) for message in (*system_prompts, *messages)
        ) + sum(len(str(tool)) for tool in tools)


def make_selection(
    *,
    provider: str = "OpenAI",
    name: str = "default-openai",
    model_name: str = "gpt-4o-mini",
) -> ModelSelection:
    return ModelSelection(
        provider=ModelProvider(provider=provider, name=name),
        model_name=model_name,
    )


def make_runtime(
    messages: Sequence[BaseMessage],
    *,
    model: ModelSelection | None = None,
) -> GraphRuntime:
    return GraphRuntime[BaseAgentState](
        state={
            "messages": list(messages),
            "model": model or make_selection(),
        },
        additional_args=(),
        additional_keywords={},
    )


def make_request(
    messages: Sequence[BaseMessage],
    *,
    budget: ContextBudget | None = None,
    model: ModelSelection | None = None,
) -> CompactionRequest:
    return CompactionRequest(
        runtime=make_runtime(messages, model=model),
        system_prompts=(),
        tools=(),
        budget=budget
        or ContextBudget(
            max_context_tokens=1_000,
            reserved_output_tokens=100,
            safety_margin_tokens=0,
        ),
    )


def make_context(
    messages: Sequence[BaseMessage],
    *,
    current_tokens: int = 0,
    budget: ContextBudget | None = None,
) -> CompactionContext:
    request = make_request(messages, budget=budget)
    entries = tuple(
        CompactedMessage(
            rendered=message,
            sources=(
                MessageRef(
                    index=index,
                    message_id=getattr(message, "id", None),
                ),
            ),
            kind="identity",
            layer="identity",
        )
        for index, message in enumerate(messages)
    )
    return CompactionContext(
        request=request,
        entries=entries,
        current_tokens=current_tokens,
    )


def exchange(
    call_id: str, result: str, *, return_direct: bool = False
) -> list[BaseMessage]:
    return [
        AIMessage(
            content="",
            tool_calls=[{"name": "lookup", "args": {"q": call_id}, "id": call_id}],
        ),
        ToolMessage(
            content=result,
            tool_call_id=call_id,
            name="lookup",
            additional_kwargs={"return_direct": return_direct},
        ),
    ]


class RecordingLayer:
    name = "recording"

    def __init__(self) -> None:
        self.calls = 0
        self.tokens_seen: list[int] = []

    async def apply(self, context: CompactionContext) -> CompactionContext:
        self.calls += 1
        self.tokens_seen.append(context.current_tokens)
        return context


class RewriteLayer:
    name = "rewrite"

    async def apply(self, context: CompactionContext) -> CompactionContext:
        entries = list(context.entries)
        for index, entry in enumerate(entries):
            if isinstance(entry.rendered, HumanMessage):
                entries[index] = CompactedMessage(
                    rendered=HumanMessage(content="short"),
                    sources=entry.sources,
                    kind="rewrite",
                    layer=self.name,
                )
                break
        return context.with_entries(tuple(entries))


async def test_pipeline_calls_every_layer_without_global_budget_gate() -> None:
    recorder = RecordingLayer()
    counter = CharacterTokenCounter()
    messages = [HumanMessage(content="historical " * 20), HumanMessage(content="now")]
    result = await PipelineCompactor(
        token_counter=counter,
        layers=(recorder,),
    ).acompact(
        make_request(
            messages,
            budget=ContextBudget(
                max_context_tokens=1_000,
                reserved_output_tokens=100,
                safety_margin_tokens=0,
            ),
        )
    )

    assert recorder.calls == 1
    assert result.applied_layers == ()
    assert result.original_tokens == result.compacted_tokens


async def test_pipeline_recounts_and_passes_current_tokens_to_next_layer() -> None:
    first = RewriteLayer()
    second = RecordingLayer()
    messages = [HumanMessage(content="historical " * 20), HumanMessage(content="now")]

    result = await PipelineCompactor(
        token_counter=CharacterTokenCounter(),
        layers=(first, second),
    ).acompact(make_request(messages))

    assert second.calls == 1
    assert second.tokens_seen == [result.compacted_tokens]
    assert result.applied_layers == ("rewrite",)
    assert result.model_messages[-1] == messages[-1]


def test_protection_rejects_incomplete_exchange_before_rewriting() -> None:
    messages = [
        HumanMessage(content="old one"),
        *exchange("old-call", "old result"),
        HumanMessage(content="recent"),
        AIMessage(
            content="",
            tool_calls=[{"name": "lookup", "args": {}, "id": "incomplete"}],
        ),
    ]
    with pytest.raises(ContextCompactionError, match="unfinished tool call"):
        message_groups(messages)


async def test_tool_result_compactor_rewrites_only_large_results() -> None:
    messages = [
        HumanMessage(content="old"),
        *exchange("old-call", "x" * 400),
        HumanMessage(content="middle"),
        *exchange("new-call", "new"),
        HumanMessage(content="latest"),
    ]
    original = messages[2].content
    context = make_context(messages)

    result = await ToolResultCompactor(max_characters=80).apply(context)

    assert len(result.actions) == 1
    compacted = result.entries[1].rendered
    assert isinstance(compacted, AIMessage)
    compacted_tool = result.entries[2].rendered
    assert isinstance(compacted_tool, ToolMessage)
    assert len(compacted_tool.content) <= 80
    assert compacted_tool.tool_call_id == "old-call"
    assert compacted_tool.additional_kwargs["return_direct"] is False
    assert "truncated" in compacted_tool.content
    assert messages[2].content == original


async def test_attachment_compactor_preserves_legacy_message_with_no_trusted_boundary() -> (
    None
):
    old = HumanMessage(
        content=[{"type": "text", "text": "old prompt"}],
        additional_kwargs={
            "attachments": [
                {
                    "file_id": "file-1",
                    "original_filename": "resume.pdf",
                    "injection_mode": "text",
                }
            ],
            "display_content": "old prompt",
            "requires_image_input": False,
            "custom": "kept",
        },
    )
    latest = HumanMessage(content="latest")
    context = make_context([old, latest])

    result = await HistoricalAttachmentCompactor().apply(context)

    rewritten = result.entries[0].rendered
    assert isinstance(rewritten, HumanMessage)
    assert rewritten == old
    assert not result.actions
    assert rewritten.additional_kwargs == old.additional_kwargs
    assert result.entries[1].rendered == latest
    assert old.content == [{"type": "text", "text": "old prompt"}]


def test_context_compaction_config_no_longer_contains_reasoning_setting() -> None:
    settings = ContextCompactionConfig()

    assert not hasattr(settings, "keep_recent_reasoning_messages")
    assert not hasattr(settings, "keep_recent_turns")
    assert settings.trigger_input_ratio == 0.85
    assert settings.summary_token_cap is None
    legacy = ContextCompactionConfig.model_validate(
        {
            "keep_recent_turns": 4,
            "trigger_input_ratio": 0.8,
            "target_input_ratio": 0.60,
            "summary_max_tokens": 4000,
        }
    )
    assert legacy == settings
    assert (
        ContextCompactionConfig.model_validate(
            {"summary_max_tokens": 1200}
        ).summary_token_cap
        == 1200
    )


def test_only_enabled_supervisor_path_builds_the_fixed_compaction_pipeline() -> None:
    disabled_config = Config(
        context_compaction=ContextCompactionConfig(enabled=False),
    )
    enabled_config = Config(
        context_compaction=ContextCompactionConfig(enabled=True),
    )

    assert build_supervisor_compactor(disabled_config) is None
    supervisor_compactor = build_supervisor_compactor(enabled_config)
    assert isinstance(supervisor_compactor, PipelineCompactor)
    assert [layer.name for layer in supervisor_compactor.layers] == [
        "historical_tool_results",
        "historical_attachments",
        "auto_compact",
    ]
    assert ModelCallGraph(config=enabled_config).compactor is None
    assert "compact" in SupervisorAgent(config=enabled_config)._model_call_node.nodes
    assert (
        "compact" not in SupervisorAgent(config=disabled_config)._model_call_node.nodes
    )


async def test_token_counter_includes_reasoning_forwarded_by_deepseek() -> None:
    counter = ApproximateTokenCounter()

    without_reasoning = await counter.acount(
        system_prompts=(),
        messages=[AIMessage(content="answer")],
        tools=(),
    )
    with_reasoning = await counter.acount(
        system_prompts=(),
        messages=[
            AIMessage(
                content="answer",
                additional_kwargs={"reasoning_content": "historical reasoning" * 100},
            )
        ],
        tools=(),
    )

    assert with_reasoning > without_reasoning


@pytest.mark.parametrize("kind", ["json", "text", "invalid_json"])
@pytest.mark.parametrize("character_limit", [1, 2, 8, 80, 6000])
async def test_tool_result_omission_is_honest_stable_and_size_checked(
    kind: str,
    character_limit: int,
) -> None:
    raw_text = 'Quoted "text" and newline\n' * 500
    content = (
        json.dumps({"error": "known", "source_ref": "src", "data": raw_text})
        if kind == "json"
        else ("{invalid:" if kind == "invalid_json" else "") + raw_text
    )
    call, original = exchange("out", content)
    assert isinstance(original, ToolMessage)
    original.status = "error"
    original.artifact = {"raw": raw_text}
    layer = ToolResultCompactor(max_characters=character_limit)
    context = make_context([HumanMessage(content="query"), call, original])
    result = await layer.apply(context)
    rewritten = result.entries[-1].rendered
    assert isinstance(rewritten, ToolMessage)

    if character_limit <= 8:
        assert rewritten == original
        assert any(
            "tool_result_limit_too_small" in warning for warning in result.warnings
        )
    else:
        assert isinstance(rewritten.content, str)
        assert len(rewritten.content) <= character_limit
        assert rewritten.content != original.content
        if kind == "json":
            decoded = json.loads(rewritten.content)
            assert decoded["truncated"] is True
            assert decoded["tool_status"] == "error"
            assert decoded["source_ref"] == "src"
        else:
            assert rewritten.content.startswith("[Tool result truncated, status=error]")
    assert rewritten.status == "error" and rewritten.name == "lookup"
    assert rewritten.tool_call_id == original.tool_call_id
    assert rewritten.artifact == original.artifact
    assert original.content == content
    assert (await layer.apply(result)).entries == result.entries


@pytest.mark.parametrize("content", ["0", "false", "null", "{}", "[]"])
async def test_original_small_business_values_survive(content: str) -> None:
    messages = [HumanMessage(content="query"), *exchange("out", content)]
    result = await ToolResultCompactor(max_characters=8).apply(make_context(messages))
    assert not result.actions
    assert result.model_messages == messages


@pytest.mark.parametrize(
    "fault",
    [
        "missing_call_id",
        "duplicate_call",
        "orphan",
        "duplicate_result",
        "missing_result_id",
    ],
)
def test_invalid_tool_protocol_is_rejected_without_modification(fault: str) -> None:
    call, result = exchange("valid", "value")
    assert isinstance(call, AIMessage) and isinstance(result, ToolMessage)
    history: list[BaseMessage] = [call, result]
    if fault == "missing_call_id":
        call.tool_calls[0]["id"] = None
    elif fault == "duplicate_call":
        call.tool_calls.append(call.tool_calls[0])
    elif fault == "orphan":
        history.pop(0)
    elif fault == "duplicate_result":
        history.append(result)
    else:
        result.tool_call_id = ""
    with pytest.raises(ContextCompactionError, match="Invalid tool exchange"):
        message_groups(history)


@pytest.mark.parametrize(
    "fault", ["reused_id", "unknown_block", "orphan_result", "other_provider"]
)
async def test_legacy_responses_repair_still_blocks_ambiguous_tool_exchanges(
    fault: str,
) -> None:
    call_id = "unknown" if fault == "unknown_block" else "bad"
    block: dict = {
        "type": "function_call",
        "call_id": call_id,
        "name": "lookup",
        "arguments": "{",
    }
    if fault == "other_provider":
        block = {"type": "tool_use", "id": call_id, "name": "lookup", "input": {}}
    message = AIMessage(
        content=[{"type": "text", "text": "Earlier assistant text"}, block],
        invalid_tool_calls=[
            {"id": "bad", "name": "lookup", "args": "{", "error": "invalid JSON"}
        ],
        tool_calls=[{"id": "bad", "name": "lookup", "args": {}}]
        if fault == "reused_id"
        else [],
    )
    history: list[BaseMessage] = [message]
    if fault == "orphan_result":
        history.append(ToolMessage(content="unknown result", tool_call_id="bad"))
    original = message.model_dump()

    with pytest.raises(ContextCompactionError, match="Invalid tool exchange"):
        await PipelineCompactor(
            token_counter=CharacterTokenCounter(), layers=()
        ).acompact(make_request(history))
    assert message.model_dump() == original


async def test_legacy_sidecar_placeholders_are_rebuilt_from_the_raw_tool_result() -> (
    None
):
    user = HumanMessage(content="latest", id="user")
    call, original = exchange("lookup", "A verified result with supporting evidence.")
    call.id = "assistant"
    original.id = "result"
    assert isinstance(original, ToolMessage)
    prior = original.model_copy(update={"content": "0"})
    raw = [user, call, original]
    snapshot: ContextCompactionSnapshot = {
        "messages": [user, call, prior],
        "source_message_count": 3,
        "source_message_ids": ["user", "assistant", "result"],
        "status": "complete",
        "auto_compacted": True,
    }
    assert (
        model_messages_for_state({"messages": raw, "context_compaction": snapshot})
        == raw
    )


async def test_local_stages_can_change_between_calls_without_rebuilding_pipeline():
    from schemas.context_compaction import CompactionStages

    stages = CompactionStages(
        auto_compact=False, historical_tool_results=False, current_turn=False
    )
    pipeline = build_supervisor_compactor(
        Config(), token_counter=CharacterTokenCounter(), load_stages=lambda: stages
    )
    assert pipeline is not None
    req = make_request([HumanMessage(content="work"), *exchange("call", "a" * 12000)])
    assert not (await pipeline.acompact(req)).applied_layers
    stages = CompactionStages(auto_compact=False, current_turn=False)
    assert "historical_tool_results" in (await pipeline.acompact(req)).applied_layers
    stages = CompactionStages(auto_compact=False, historical_tool_results=False)
    assert "current_turn" in (await pipeline.acompact(req)).applied_layers
