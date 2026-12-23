from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import override

from langchain_core.messages import (
    BaseMessage,
)

from agent.tools.chat_media import with_requested_media
from agent.tools.chat_paste import defer_paste_pages, fit_paste_pages
from schemas.config.base import Config, ContextCompactionConfig
from schemas.context_compaction import CompactionStages
from utils.chat_attachment_content import media_references_only

from ..base import ContextCompactionStatus
from .budget import DefaultContextBudgetPolicy
from .durable import FORMAT_VERSION, durable_snapshot, normalized_revision
from .errors import ContextCompactionError
from .layers import (
    AutoCompactLayer,
    HistoricalAttachmentCompactor,
    ToolResultCompactor,
)
from .models import (
    CompactionContext,
    CompactionRequest,
    CompactionResult,
)
from .protection import check_progress, message_groups
from .protocols import (
    CompactionLayer,
    CompactionModelResolver,
    Compactor,
    TokenCounter,
)
from .retrieval import bound_registry, can_read_image_pages
from .token_counter import ApproximateTokenCounter
from .views import (
    model_messages_for_state,
    read_snapshot,
    view_entries,
    with_image_pages,
)


class PipelineCompactor(Compactor):
    """Build and verify a temporary model view before it can enter the sidecar."""

    def __init__(
        self,
        *,
        token_counter: TokenCounter,
        layers: Sequence[CompactionLayer],
        load_stages: Callable[[], CompactionStages] | None = None,
    ) -> None:
        self.token_counter = token_counter
        self.layers = tuple(layers)
        self.load_stages = load_stages

    @override
    async def acompact(self, request: CompactionRequest) -> CompactionResult:
        if self.load_stages:
            request = replace(request, stages=await asyncio.to_thread(self.load_stages))
        stages = request.stages
        raw_messages = tuple(
            message
            for message in request.runtime.state.get("messages", ())
            if isinstance(message, BaseMessage)
        )
        registry = bound_registry(request.tools)
        if registry and registry.missing_file_grant:
            raise ContextCompactionError("Attachment access changed for this thread.")
        if registry and registry.resources:
            registry = await asyncio.to_thread(registry.for_request)
        snapshot = read_snapshot(
            request.runtime.state, raw_messages, registry, request.thread_id
        )
        entries = view_entries(raw_messages, snapshot, registry)
        message_groups([entry.rendered for entry in entries])
        if registry:
            entries = tuple(
                replace(entry, rendered=media_references_only(entry.rendered))
                for entry in entries
            )
        if registry and can_read_image_pages(request.tools):
            entries = with_image_pages(entries, registry)
        pages = {}
        if not request.manual or request.estimate_only:
            rendered, pages = defer_paste_pages([entry.rendered for entry in entries])
            if pages:
                entries = tuple(
                    replace(entry, rendered=message)
                    for entry, message in zip(entries, rendered, strict=True)
                )
        if not request.manual and not request.estimate_only:
            check_progress(raw_messages)
        original = request.runtime.state.get("context_compaction")
        base = original.get("revision", 0) if isinstance(original, dict) else 0
        context = CompactionContext(
            tool_schemas=ApproximateTokenCounter.tool_schemas(request.tools)
            if type(self.token_counter) is ApproximateTokenCounter
            else (),
            base_revision=normalized_revision(base),
            request=request,
            entries=entries,
            current_tokens=0,
            registry=registry,
            snapshot=snapshot,
        )
        original_tokens = await self._count(context)
        context = context.with_current_tokens(original_tokens)
        pending = bool(snapshot and snapshot["status"] == "pending_auto_compact")
        invalidated = (
            isinstance(original, dict)
            and original.get("format_version") == FORMAT_VERSION
            and snapshot is None
        )
        for layer in self.layers:
            if request.estimate_only and layer.name == AutoCompactLayer.name:
                break
            try:
                if (
                    layer.name == AutoCompactLayer.name
                    and (stages.auto_compact or stages.current_turn)
                    and not request.manual
                    and context.current_tokens >= request.budget.trigger_input_tokens
                ):
                    check_progress(raw_messages, refill=True)
                candidate = await layer.apply(context)
                if layer.name == AutoCompactLayer.name:
                    context = candidate
                    continue
                if candidate.entries == context.entries:
                    context = candidate
                    continue
                message_groups(candidate.model_messages)
                tokens = await self._count(candidate)
                if tokens < context.current_tokens:
                    context = candidate.with_current_tokens(tokens).mark_layer(
                        layer.name
                    )
                else:
                    context = context.add_warnings(
                        f"{layer.name}: no estimated token savings."
                    )
            except ContextCompactionError as error:
                if request.trace is not None:
                    request.trace["rejection"] = str(error)
                partial = self._result(
                    context,
                    raw_messages,
                    original_tokens,
                    status="pending_auto_compact",
                )
                if (
                    snapshot is None
                    and isinstance(original, dict)
                    and original.get("auto_compacted")
                ):
                    # A failed migration must not replace the previous durable state.
                    raise
                raise error.with_partial_result(partial)
        if (
            not request.manual
            and not request.estimate_only
            and stages.auto_compact
            and context.current_tokens >= request.budget.trigger_input_tokens
        ):
            raise ContextCompactionError(
                "Auto-compaction is required before inference."
            )
        if pages:
            ceiling = request.budget.request_input_ceiling(
                auto_compact=stages.auto_compact,
                target=context.target if context.summary is not None else None,
            )
            remaining = ceiling - context.current_tokens
            # Reserve fixed-size clips first. Text pages can use any space left.
            _, reserved = await with_requested_media(
                context.model_messages,
                request.tools,
                remaining,
                counter=self.token_counter,
                estimate_only=True,
            )
            messages, extra = await fit_paste_pages(
                context.model_messages,
                pages,
                remaining - max(0, reserved),
                self.token_counter,
            )
            context = context.with_entries(
                tuple(
                    replace(entry, rendered=message)
                    for entry, message in zip(context.entries, messages, strict=True)
                )
            ).with_current_tokens(context.current_tokens + extra)
            original_tokens += extra
        if request.estimate_only:
            return self._result(
                context, raw_messages, context.current_tokens, status="complete"
            )
        if context.summary is not None:
            original_tokens = (
                context.target.before if context.target else original_tokens
            )
        elif request.manual:
            original_tokens = context.current_tokens
        return self._result(
            context,
            raw_messages,
            original_tokens,
            status="complete",
            force_persist=not request.manual and (pending or invalidated),
        )

    @staticmethod
    def _result(
        context: CompactionContext,
        raw_messages: Sequence[BaseMessage],
        original_tokens: int,
        *,
        status: ContextCompactionStatus,
        force_persist: bool = False,
    ) -> CompactionResult:
        accepted = context.summary is not None
        durable = durable_snapshot(context, raw_messages, status)
        return CompactionResult(
            entries=context.entries,
            actions=context.actions,
            original_tokens=original_tokens,
            compacted_tokens=context.current_tokens,
            applied_layers=context.applied_layers,
            warnings=context.warnings,
            auto_compacted_this_run=accepted,
            auto_compact_enabled=context.request.stages.auto_compact,
            deleted_indexes=context.registry.deleted if context.registry else None,
            durable=durable,
            target=context.target,
            should_persist_snapshot=accepted or force_persist or status != "complete",
        )

    async def _count(self, context: CompactionContext) -> int:
        return await self.token_counter.acount(
            system_prompts=context.request.system_prompts,
            messages=context.model_messages,
            tools=context.tool_schemas or context.request.tools,
        )


def build_supervisor_compactor(
    config: Config,
    *,
    model_resolver: CompactionModelResolver | None = None,
    token_counter: TokenCounter | None = None,
    budget_policy: DefaultContextBudgetPolicy | None = None,
    load_stages: Callable[[], CompactionStages] | None = None,
) -> Compactor | None:
    settings: ContextCompactionConfig = config.context_compaction
    if not settings.enabled:
        return None

    counter = token_counter if token_counter is not None else ApproximateTokenCounter()
    budget_policy = budget_policy or DefaultContextBudgetPolicy(settings)
    return PipelineCompactor(
        token_counter=counter,
        load_stages=load_stages,
        layers=(
            ToolResultCompactor(
                max_characters=settings.tool_result_max_characters,
            ),
            HistoricalAttachmentCompactor(
                enabled=load_stages is not None
                or settings.compact_historical_attachments,
            ),
            AutoCompactLayer(
                model_resolver=model_resolver,
                budget_policy=budget_policy,
                token_counter=counter,
            ),
        ),
    )


__all__ = [
    "PipelineCompactor",
    "build_supervisor_compactor",
    "model_messages_for_state",
]
