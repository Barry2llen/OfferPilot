from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import override

from langchain_core.messages import (
    BaseMessage,
)

from schemas.config.base import Config, ContextCompactionConfig
from utils.custom_events import adispatch_custom_event_safely
from utils.logger import logger

from ..base import ContextCompactionStatus
from .budget import DefaultContextBudgetPolicy
from .durable import durable_snapshot, normalized_revision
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
from .protection import message_groups, protect_entries
from .protocols import (
    CompactionLayer,
    CompactionModelResolver,
    Compactor,
    TokenCounter,
)
from .retrieval import bound_registry
from .token_counter import ApproximateTokenCounter
from .views import (
    model_messages_for_state,
    read_snapshot,
    view_entries,
)


class PipelineCompactor(Compactor):
    """Build and verify a temporary model view before it can enter the sidecar."""

    def __init__(
        self,
        *,
        token_counter: TokenCounter,
        keep_recent_turns: int,
        layers: Sequence[CompactionLayer],
    ) -> None:
        if keep_recent_turns < 0:
            raise ValueError("keep_recent_turns must be non-negative.")
        self.token_counter = token_counter
        self.keep_recent_turns = keep_recent_turns
        self.layers = tuple(layers)

    @override
    async def acompact(self, request: CompactionRequest) -> CompactionResult:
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
            snapshot = await asyncio.to_thread(
                read_snapshot, request.runtime.state, raw_messages, registry
            )
        else:
            snapshot = read_snapshot(request.runtime.state, raw_messages, registry)
        entries, rebuilt = view_entries(raw_messages, snapshot, registry)
        if registry and rebuilt and not any(e.kind == "summary" for e in entries):
            snapshot = None
        if (
            registry
            and request.runtime.state.get("context_compaction")
            and snapshot is None
        ):
            rebuilt = True
        original = request.runtime.state.get("context_compaction")
        base = original.get("revision", 0) if isinstance(original, dict) else 0
        context = CompactionContext(
            tool_schemas=ApproximateTokenCounter.tool_schemas(request.tools)
            if type(self.token_counter) is ApproximateTokenCounter
            else (),
            base_revision=normalized_revision(base),
            request=request,
            entries=protect_entries(entries, keep_recent_turns=self.keep_recent_turns),
            current_tokens=0,
            registry=registry,
            snapshot=snapshot,
        )
        original_tokens = await self._count(context)
        context = context.with_current_tokens(original_tokens)
        pending = bool(snapshot and snapshot["status"] == "pending_auto_compact")
        logger.debug(
            "Compaction view: raw={}, view={}, tokens={}, pending={}, hard={}, trigger={}, target={}.",
            len(raw_messages),
            len(entries),
            original_tokens,
            pending,
            request.budget.available_input_tokens,
            request.budget.trigger_input_tokens,
            request.budget.target_input_tokens,
        )

        def block(error: ContextCompactionError) -> ContextCompactionError:
            return error.with_partial_result(
                self._result(
                    context,
                    raw_messages,
                    original_tokens,
                    status="pending_auto_compact",
                    force_persist=True,
                )
            )

        for layer in self.layers:
            try:
                candidate = await self._apply_layer(layer, context, pending=pending)
            except ContextCompactionError as error:
                raise block(error)
            context = candidate

        if context.current_tokens > request.budget.available_input_tokens:
            raise block(
                ContextCompactionError(
                    "Model input exceeds the hard limit with required content preserved."
                )
            )
        if pending and not any(
            layer.name == AutoCompactLayer.name for layer in self.layers
        ):
            raise block(
                ContextCompactionError(
                    "Pending auto-compaction requires a summary layer."
                )
            )

        diagnostics = [
            ("WARNING", warning)
            for warning in context.warnings
            if warning.startswith("soft_degraded: ")
        ]
        budget = request.budget
        if (
            diagnostics or AutoCompactLayer.name in context.applied_layers
        ) and context.current_tokens > budget.target_input_tokens:
            reason = (
                "Kept the verified view after the summary failed."
                if diagnostics
                else "The accepted summary left the assembled input above the target."
            )
            warning = f"target_unmet: {reason}"
            context = context.add_warnings(warning)
            diagnostics.append(("INFO", warning))

        for level, diagnostic in diagnostics:
            event, _, reason = diagnostic.partition(": ")
            logger.log(
                level,
                "Context compaction {}: reason={} B={} H={} L={} "
                "before_tokens={} after_tokens={} continue_inference=True",
                event,
                reason,
                budget.available_input_tokens,
                budget.trigger_input_tokens,
                budget.target_input_tokens,
                original_tokens,
                context.current_tokens,
            )
        return self._result(
            context,
            raw_messages,
            original_tokens,
            status="complete",
            force_persist=rebuilt or pending,
        )

    async def _apply_layer(
        self,
        layer: CompactionLayer,
        context: CompactionContext,
        *,
        pending: bool,
    ) -> CompactionContext:
        is_summary_layer = layer.name == AutoCompactLayer.name
        verify_summary = False
        try:
            candidate = await layer.apply(context)
            if candidate.entries == context.entries:
                return candidate
            # Verify the assembled view before treating an edit as a saving.
            verify_summary = is_summary_layer
            if layer.name == HistoricalAttachmentCompactor.name:
                candidate = candidate.with_entries(
                    protect_entries(
                        candidate.entries, keep_recent_turns=self.keep_recent_turns
                    )
                )
            else:
                message_groups(candidate.model_messages)
            tokens = await self._count(candidate)
            if (
                is_summary_layer
                and tokens > context.request.budget.available_input_tokens
            ):
                raise ContextCompactionError(
                    "Auto-compaction produced input above the hard limit."
                )
            if tokens >= context.current_tokens and not (is_summary_layer and pending):
                if is_summary_layer:
                    raise ContextCompactionError(
                        "Auto-compaction did not reduce estimated model input."
                    )
                return context.add_warnings(
                    f"{layer.name}: no estimated token savings."
                )
        except Exception as error:
            detail = f"{layer.name} failed ({type(error).__name__})."
            if is_summary_layer:
                if (
                    not pending
                    and context.current_tokens
                    <= context.request.budget.available_input_tokens
                ):
                    if verify_summary:
                        await adispatch_custom_event_safely(
                            "on_context_compaction", {"phase": "failed"}
                        )
                    reason = (
                        str(error)
                        if isinstance(error, ContextCompactionError)
                        else detail
                    )
                    return context.add_warnings(f"soft_degraded: {reason}")
                if isinstance(error, ContextCompactionError):
                    raise
                raise ContextCompactionError(detail) from error
            # Keep the last verified view and allow the following layers to try.
            return context.add_warnings(detail)

        logger.debug(
            "Compaction layer {}: before={}, after={}, actions={}.",
            layer.name,
            context.current_tokens,
            tokens,
            len(candidate.actions) - len(context.actions),
        )
        return candidate.with_current_tokens(tokens).mark_layer(layer.name)

    @staticmethod
    def _result(
        context: CompactionContext,
        raw_messages: Sequence[BaseMessage],
        original_tokens: int,
        *,
        status: ContextCompactionStatus,
        force_persist: bool = False,
    ) -> CompactionResult:
        accepted_summary = status == "complete" and any(
            action.layer == AutoCompactLayer.name and action.kind == "summarize"
            for action in context.actions
        )
        return CompactionResult(
            entries=context.entries,
            actions=context.actions,
            original_tokens=original_tokens,
            compacted_tokens=context.current_tokens,
            applied_layers=context.applied_layers,
            warnings=context.warnings,
            history_digest=context.registry.prefixes[-1] if context.registry else None,
            source_message_count=len(raw_messages),
            source_message_ids=tuple(message.id for message in raw_messages),
            snapshot_status=status,
            auto_compacted=accepted_summary
            or bool(context.snapshot and context.snapshot["auto_compacted"]),
            auto_compacted_this_run=accepted_summary,
            deleted_indexes=context.registry.deleted if context.registry else None,
            durable=durable_snapshot(context, raw_messages, status, accepted_summary)
            if context.registry
            else None,
            should_persist_snapshot=force_persist
            or accepted_summary
            or (not context.registry and bool(context.applied_layers))
            or bool(
                context.registry
                and context.snapshot
                and "revision" not in context.snapshot
            ),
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
) -> Compactor | None:
    settings: ContextCompactionConfig = config.context_compaction
    if not settings.enabled:
        return None

    counter = token_counter if token_counter is not None else ApproximateTokenCounter()
    budget_policy = budget_policy or DefaultContextBudgetPolicy(settings)
    return PipelineCompactor(
        token_counter=counter,
        keep_recent_turns=settings.keep_recent_turns,
        layers=(
            ToolResultCompactor(
                max_characters=settings.tool_result_max_characters,
            ),
            HistoricalAttachmentCompactor(
                enabled=settings.compact_historical_attachments,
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
