"""One blocking, single-batch text handoff per trigger, with at most one repair."""

import asyncio
from dataclasses import replace
from time import perf_counter

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from openai import LengthFinishReasonError

from schemas.model_selection import ModelSelection
from services.model_capacity_service import ResolvedModelCapacity
from utils.custom_events import adispatch_custom_event_safely
from utils.message_content import extract_text_content
from utils.model_connection import resolve_model_connection

from ...models.chat import load_chat_model
from ...models.output_limits import (
    OutputLimitError,
    configured_output_limit,
    minimum_output_limit,
    summary_output_selection,
    summary_thinking_reserve,
)
from ..budget import DefaultContextBudgetPolicy
from ..errors import ContextCompactionError
from ..model_resolver import RuntimeCompactionModelResolver
from ..models import CompactedMessage, CompactionAction, CompactionContext
from ..protocols import CompactionModelResolver, TokenCounter
from ..summary_input import (
    HANDOFF_PROMPT,
    attachment_manifest,
    handoff_entries,
    resident,
    summary_input,
)

_LIMITS = (
    (16000, 2000),
    (32000, 4000),
    (64000, 6000),
    (128000, 8000),
    (256000, 12000),
    (512000, 16000),
    (1000000, 24000),
)


def generation_limit(before: int) -> int:
    """Piecewise linear interpolation, rounded down, constant outside the anchors."""
    for (left, lo), (right, hi) in zip(_LIMITS, _LIMITS[1:]):
        if before <= right:
            return lo + max(0, before - left) * (hi - lo) // (right - left)
    return _LIMITS[-1][1]


def _truncated(reply: AIMessage) -> bool:
    metadata = reply.response_metadata
    return any(
        str(metadata.get(k, "")).lower()
        in {
            "length",
            "max_tokens",
            "max_output_tokens",
            "incomplete",
            "model_context_window_exceeded",
        }
        for k in ("finish_reason", "stop_reason", "status", "finishReason")
    )


class AutoCompactLayer:
    name = "auto_compact"

    def __init__(
        self,
        *,
        model_resolver: CompactionModelResolver | None = None,
        budget_policy: DefaultContextBudgetPolicy,
        token_counter: TokenCounter,
    ) -> None:
        self.model_resolver = model_resolver or RuntimeCompactionModelResolver()
        self.budget_policy = budget_policy
        self.token_counter = token_counter

    async def apply(self, context: CompactionContext) -> CompactionContext:
        request = context.request
        budget = request.budget
        if not request.manual and context.current_tokens < budget.trigger_input_tokens:
            return context
        raw = request.runtime.state.get("messages", [])
        fixed = await self._count(context, handoff_entries(raw, ""))
        target = budget.target(context.current_tokens, fixed)
        context = replace(context, target=target)
        if request.trace is not None:
            request.trace.update(
                T=target.before,
                H=target.trigger,
                P=fixed,
                L=target.low,
                T_after=None,
                attempts=[],
            )
        if not any(not resident(e.rendered) for e in context.entries):
            if request.manual:
                return context
            raise ContextCompactionError("Fixed context exceeds the compaction limit.")
        if not target.feasible:
            if request.manual and target.maximum == target.before - 1:
                return context
            raise ContextCompactionError("Fixed context exceeds the compaction limit.")
        try:
            model = (await self.model_resolver.aresolve(request.runtime)).model_copy(
                deep=True
            )
            connection = resolve_model_connection(model)
            capacity = self.budget_policy.capacity_service.resolve(model, connection)
            ceiling = min(generation_limit(target.before), target.maximum - fixed)
            for cap in (
                self.budget_policy.config.summary_token_cap,
                configured_output_limit(model),
                capacity.limits.max_output_tokens,
            ):
                if cap is not None:
                    ceiling = min(ceiling, cap)
            minimum = max(
                minimum_output_limit(model, connection),
                1 + summary_thinking_reserve(model),
            )
            if ceiling < minimum:
                if (
                    request.manual
                    and target.maximum == target.before - 1
                    and target.maximum - fixed < minimum
                ):
                    return context
                raise ContextCompactionError(
                    "The summary model output limit is too small."
                )
            model._prepared_connection = connection
            return await self._generate(context, model, capacity, minimum, ceiling)
        except ContextCompactionError:
            raise
        except OutputLimitError as exc:
            raise ContextCompactionError(
                "Cannot apply the summary output limit."
            ) from exc
        except Exception as exc:
            raise ContextCompactionError(
                f"Summary generation failed ({type(exc).__name__})."
            ) from exc

    async def _generate(
        self,
        context: CompactionContext,
        model: ModelSelection,
        capacity: ResolvedModelCapacity,
        minimum: int,
        ceiling: int,
    ) -> CompactionContext:
        request = context.request
        target = context.target
        assert target is not None
        raw = request.runtime.state.get("messages", [])
        history = summary_input(context)
        instructions = HANDOFF_PROMPT + "\n" + attachment_manifest(raw)
        repair = ""
        for attempt in range(2):
            prompt, limit, estimate = await self._preflight(
                model, capacity, history, instructions + repair, minimum, ceiling
            )
            google = model.provider.provider.lower() == "google"
            summarizer = load_chat_model(
                summary_output_selection(model, limit),
                disable_streaming=True,
                max_retries=1 if google else 0,
                _omit_default_temperature=google,
            )
            if not attempt and not request.manual:
                await adispatch_custom_event_safely(
                    "on_context_compaction", {"phase": "started"}
                )
            metric: dict = {"estimated_input": estimate, "limit": limit}
            if request.trace is not None:
                request.trace["attempts"].append(metric)
            start = perf_counter()
            try:
                # No inherited stream callbacks, business tools or implicit schema repairs.
                reply = await summarizer.ainvoke(
                    [prompt, history],
                    config={"callbacks": [], "tags": ["context_handoff"]},
                )
                if (task := asyncio.current_task()) and task.cancelling():
                    raise asyncio.CancelledError
                if request.trace is not None and reply.usage_metadata:
                    metric["usage"] = reply.usage_metadata
                    metric["estimate_error"] = (
                        estimate - reply.usage_metadata["input_tokens"]
                    )
                    metric["cached_input"] = reply.usage_metadata.get(
                        "input_token_details", {}
                    ).get("cache_read")
                text = extract_text_content(reply.content)
                truncated = _truncated(reply)
            except LengthFinishReasonError:
                truncated, text = True, ""
            except Exception as exc:
                metric["rejection"] = type(exc).__name__
                raise
            finally:
                metric["seconds"] = perf_counter() - start
            if truncated or not text.strip():
                reason = "truncated" if truncated else "empty"
                repair = f"\nPrevious response was {reason}. Return a short nonempty handoff, finishing within the allowance."
            else:
                entries = handoff_entries(raw, text)
                after = await self._count(context, entries)
                metric["T_after"] = after
                if request.trace is not None:
                    request.trace["T_after"] = after
                if target.accepts(after):
                    return (
                        replace(
                            context, entries=entries, current_tokens=after, summary=text
                        )
                        .add_actions(
                            CompactionAction(
                                self.name,
                                "summarize",
                                entries[-1].sources,
                                "Replaced the complete conversation prefix.",
                            )
                        )
                        .mark_layer(self.name)
                    )
                if request.manual and after >= target.before:
                    metric["rejection"] = "no_saving"
                    return context
                reason = "over_target"
                repair = f"\nPrevious response was too long ({after} total vs {target.maximum} allowed). Make the handoff substantially shorter."
            metric["rejection"] = reason
        raise ContextCompactionError(f"Summary rejected after two attempts ({reason}).")

    async def _preflight(
        self,
        model: ModelSelection,
        capacity: ResolvedModelCapacity,
        history: HumanMessage,
        instructions: str,
        minimum: int,
        ceiling: int,
    ) -> tuple[SystemMessage, int, int]:
        # Try the ceiling first, then find the largest output that fits this exact prompt.
        margin = self.budget_policy.config.safety_margin_tokens
        best = None
        low, high = minimum, ceiling
        while low <= high:
            limit = ceiling if high == ceiling else (low + high) // 2
            prompt = SystemMessage(
                content=f"{instructions}\nUse at most {limit} generation tokens including thinking."
            )
            estimate = await self.token_counter.acount(
                system_prompts=(prompt,), messages=(history,), tools=()
            )
            if estimate <= capacity.input_budget(limit, margin):
                best = (prompt, limit, estimate)
                low = limit + 1
            else:
                high = limit - 1
        if best is None:
            raise ContextCompactionError(
                f"The summary input exceeds the summary model's context capacity for {model.provider.name}/{model.model_name}"
            )
        return best

    async def _count(
        self, context: CompactionContext, entries: tuple[CompactedMessage, ...]
    ) -> int:
        return await self.token_counter.acount(
            system_prompts=context.request.system_prompts,
            messages=tuple(e.rendered for e in entries),
            tools=context.tool_schemas or context.request.tools,
        )


__all__ = ["AutoCompactLayer", "generation_limit"]
