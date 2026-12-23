from __future__ import annotations

from dataclasses import dataclass, field, replace
from typing import Any, Literal

from langchain_core.messages import BaseMessage
from langchain_core.tools import BaseTool
from langgraph._internal._typing import StateLike

from schemas.config.base import input_trigger
from schemas.context_compaction import CompactionStages
from schemas.model_provider import ModelConnection
from services.model_capacity_service import ResolvedModelCapacity

from ..base import (
    BaseAgentState,
    ContextCompactionSnapshot,
    ContextCompactionStatus,
    GraphRuntime,
)
from .sources import SourceRegistry

type CompactionEntryKind = Literal["identity", "rewrite", "summary"]
type CompactionActionKind = Literal["keep", "rewrite", "drop", "summarize"]


@dataclass(frozen=True, slots=True)
class MessageRef:
    """A stable reference to an original message in the graph state."""

    index: int
    message_id: str | None

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ValueError("MessageRef.index must be non-negative.")


@dataclass(frozen=True, slots=True)
class CompactedMessage:
    """A traceable model-view message stored separately from raw history."""

    rendered: BaseMessage
    sources: tuple[MessageRef, ...]
    kind: CompactionEntryKind
    layer: str


@dataclass(frozen=True, slots=True)
class ContextBudget:
    max_context_tokens: int | None
    reserved_output_tokens: int
    safety_margin_tokens: int
    trigger_input_ratio: float = 0.85
    summary_base_tokens: int = 2000
    capacity: ResolvedModelCapacity | None = None
    request_output_limit: int | None = None
    connection: ModelConnection | None = field(default=None, repr=False)
    trigger_input_tokens: int = field(init=False)

    @property
    def available_input_tokens(self) -> int:
        if self.capacity is not None:
            return self.capacity.input_budget(
                self.reserved_output_tokens, self.safety_margin_tokens
            )
        assert self.max_context_tokens is not None
        return (
            self.max_context_tokens
            - self.reserved_output_tokens
            - self.safety_margin_tokens
        )

    def __post_init__(self) -> None:
        if self.capacity is None and (
            self.max_context_tokens is None or self.max_context_tokens <= 0
        ):
            raise ValueError("max_context_tokens must be positive.")
        if self.reserved_output_tokens < 0:
            raise ValueError("reserved_output_tokens must be non-negative.")
        if self.safety_margin_tokens < 0:
            raise ValueError("safety_margin_tokens must be non-negative.")
        trigger = input_trigger(self.available_input_tokens, self.trigger_input_ratio)
        object.__setattr__(self, "trigger_input_tokens", trigger)

    def target(self, before: int, fixed: int) -> CompactionTarget:
        return CompactionTarget(
            before, self.trigger_input_tokens, fixed, self.summary_base_tokens
        )

    def request_input_ceiling(
        self, *, auto_compact: bool, target: CompactionTarget | None = None
    ) -> int:
        ceiling = self.available_input_tokens
        if auto_compact:
            ceiling = min(ceiling, self.trigger_input_tokens - 1)
        return min(ceiling, target.maximum) if target is not None else ceiling


@dataclass(frozen=True, slots=True)
class CompactionTarget:
    """One frozen baseline for initial generation, repair and final recount."""

    before: int
    trigger: int
    fixed: int
    base: int

    @property
    def triggered(self) -> bool:
        return self.before >= self.trigger

    @property
    def low(self) -> float:
        return max(self.before / 5, self.fixed + self.base)

    @property
    def maximum(self) -> int:
        # ceil(T / 5) - 1 exactly, including at integer boundaries. H is below B.
        return min(
            self.before - 1,
            self.trigger - 1,
            max((self.before - 1) // 5, self.fixed + self.base - 1),
        )

    @property
    def feasible(self) -> bool:
        return self.maximum > self.fixed

    def accepts(self, after: int) -> bool:
        return after <= self.maximum


@dataclass(frozen=True, slots=True)
class CompactionAction:
    layer: str
    kind: CompactionActionKind
    sources: tuple[MessageRef, ...]
    reason: str


@dataclass(frozen=True, slots=True)
class CompactionRequest[State: StateLike = BaseAgentState]:
    """Inputs resolved by ModelCallGraph and runtime-visible state."""

    runtime: GraphRuntime[State]
    system_prompts: tuple[BaseMessage, ...]
    tools: tuple[BaseTool, ...]
    budget: ContextBudget
    manual: bool = False
    estimate_only: bool = False
    thread_id: str = ""
    trace: dict[str, Any] | None = None
    stages: CompactionStages = field(default_factory=CompactionStages)


@dataclass(frozen=True, slots=True)
class CompactionContext[State: StateLike = BaseAgentState]:
    """The immutable temporary model view passed through all layers."""

    request: CompactionRequest[State]
    entries: tuple[CompactedMessage, ...]
    current_tokens: int
    registry: SourceRegistry | None = None
    actions: tuple[CompactionAction, ...] = ()
    applied_layers: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    snapshot: ContextCompactionSnapshot | None = None
    base_revision: int = 0
    target: CompactionTarget | None = None
    summary: str | None = None
    coverage_end: int = 0
    # Request-local only. The graph independently recounts the live tools before use.
    tool_schemas: tuple[dict[str, Any], ...] = ()

    @property
    def model_messages(self) -> list[BaseMessage]:
        return [entry.rendered for entry in self.entries]

    def with_entries(
        self,
        entries: tuple[CompactedMessage, ...],
    ) -> CompactionContext[State]:
        return replace(self, entries=entries)

    def with_current_tokens(self, current_tokens: int) -> CompactionContext[State]:
        if current_tokens < 0:
            raise ValueError("current_tokens must be non-negative.")
        return replace(self, current_tokens=current_tokens)

    def add_actions(
        self,
        *actions: CompactionAction,
    ) -> CompactionContext[State]:
        return replace(self, actions=(*self.actions, *actions))

    def mark_layer(self, name: str) -> CompactionContext[State]:
        if name in self.applied_layers:
            return self
        return replace(self, applied_layers=(*self.applied_layers, name))

    def add_warnings(self, *warnings: str) -> CompactionContext[State]:
        new_warnings = tuple(warning for warning in warnings if warning)
        if not new_warnings:
            return self
        return replace(self, warnings=(*self.warnings, *new_warnings))


@dataclass(frozen=True, slots=True)
class CompactionResult:
    entries: tuple[CompactedMessage, ...]
    actions: tuple[CompactionAction, ...]
    original_tokens: int
    compacted_tokens: int
    applied_layers: tuple[str, ...]
    durable: ContextCompactionSnapshot
    warnings: tuple[str, ...] = ()
    auto_compacted_this_run: bool = False
    should_persist_snapshot: bool = False
    auto_compact_enabled: bool = True
    target: CompactionTarget | None = None
    deleted_indexes: frozenset[int] | None = None

    @property
    def model_messages(self) -> list[BaseMessage]:
        return [entry.rendered for entry in self.entries]

    def build_snapshot(self) -> ContextCompactionSnapshot:
        return self.durable


__all__ = [
    "CompactionAction",
    "CompactionActionKind",
    "CompactionContext",
    "CompactionTarget",
    "CompactionEntryKind",
    "CompactionRequest",
    "CompactionResult",
    "ContextCompactionSnapshot",
    "ContextCompactionStatus",
    "ContextBudget",
    "CompactedMessage",
    "MessageRef",
]
