from __future__ import annotations

from abc import ABC, abstractmethod
from typing import (
    Annotated,
    Any,
    Awaitable,
    Literal,
    NamedTuple,
    NotRequired,
    Sequence,
    TypedDict,
    cast,
)

from langchain_core.messages import BaseMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.schema import StreamEvent
from langgraph._internal._typing import StateLike
from langgraph.cache.base import BaseCache
from langgraph.graph import StateGraph, add_messages
from langgraph.graph.state import CompiledStateGraph
from langgraph.store.base import BaseStore
from langgraph.types import All, Checkpointer

from schemas.config import load_config
from schemas.config.base import Config
from schemas.model_selection import ModelSelection
from utils.stream import StreamEventHandler, render_stream_events

from .annotations.types import Displace, MaybeCallable

type ContextCompactionStatus = Literal["complete", "pending_auto_compact"]


class ContextCompactionSnapshot(TypedDict):
    """Durable memory and coverage, or a legacy rendered sidecar."""

    messages: NotRequired[list[BaseMessage]]
    format_version: NotRequired[int]
    summary: NotRequired[str]
    user_input_count: NotRequired[int]
    deleted_indexes: NotRequired[list[int]]
    source_message_count: int
    source_message_ids: list[str | None]
    status: ContextCompactionStatus
    history_digest: NotRequired[str]
    auto_compacted: bool
    revision: NotRequired[int]
    memory_digest: NotRequired[str]
    retained_indexes: NotRequired[list[int]]
    evidence: NotRequired[dict[str, int]]
    versions: NotRequired[dict[str, str]]
    source_indexes: NotRequired[list[list[int]]]


class BaseAgentState(TypedDict, total=False):
    """
    Base class for agent state. All agent states should inherit from this class.
    """

    model: Displace[MaybeCallable[ModelSelection]]
    messages: Annotated[list[BaseMessage], add_messages]
    context_compaction: NotRequired[ContextCompactionSnapshot]
    context_compaction_error: NotRequired[str | None]
    context_compaction_event_pending: NotRequired[bool]


class GraphRuntime[State: StateLike = BaseAgentState](NamedTuple):
    state: State
    additional_args: Sequence[Any]
    additional_keywords: dict[str, Any]


class BaseGraph[State: StateLike = BaseAgentState](ABC):
    config: Config
    additional_args: Sequence[Any]
    additional_keywords: dict[str, Any]

    def __init__(self, *args: Any, config: Config | None = None, **kwargs: Any) -> None:
        self.additional_args = args or ()
        self.additional_keywords = kwargs or {}
        self.config = config if config is not None else load_config()

    """Base graph"""

    @abstractmethod
    def get_graph(self) -> StateGraph[State]: ...

    def get_runtime(self, state: State) -> GraphRuntime[State]:
        return GraphRuntime[State](
            state=state,
            additional_args=self.additional_args,
            additional_keywords=self.additional_keywords,
        )

    def get_compiled_graph(
        self,
        checkpointer: Checkpointer = None,
        *,
        cache: BaseCache | None = None,
        store: BaseStore | None = None,
        interrupt_before: All | list[str] | None = None,
        interrupt_after: All | list[str] | None = None,
        debug: bool = False,
        name: str | None = None,
    ) -> CompiledStateGraph[State]:
        return self.get_graph().compile(
            checkpointer,
            cache=cache,
            store=store,
            interrupt_before=interrupt_before,
            interrupt_after=interrupt_after,
            debug=debug,
            name=name,
        )


class BaseAgent[State: StateLike = BaseAgentState](BaseGraph[State]):
    """Base agent"""

    def __init__(
        self,
        checkpointer: Checkpointer = None,
        *,
        config: Config | None = None,
        cache: BaseCache | None = None,
        store: BaseStore | None = None,
        interrupt_before: All | list[str] | None = None,
        interrupt_after: All | list[str] | None = None,
        debug: bool = False,
        name: str | None = None,
    ) -> None:
        super().__init__(config=config)
        self.checkpointer = checkpointer
        self.cache = cache
        self.store = store
        self.interrupt_before: All | list[str] | None = interrupt_before
        self.interrupt_after: All | list[str] | None = interrupt_after
        self.debug = debug
        self.name = name

    def get_agent(self) -> CompiledStateGraph[State]:
        return self.get_compiled_graph(
            checkpointer=self.checkpointer,
            cache=self.cache,
            store=self.store,
            interrupt_before=self.interrupt_before,
            interrupt_after=self.interrupt_after,
            debug=self.debug,
            name=self.name,
        )


class BaseWorkflow[Result = Any, State: StateLike = BaseAgentState](ABC):
    """
    Base class for all workflows.
    """

    def __init__(self, agent: BaseAgent[State]) -> None:
        self.config = agent.config
        self.agent = agent.get_agent()

    def _graph_config(self) -> RunnableConfig:
        return RunnableConfig(recursion_limit=self.config.graph_recursion_limit)

    @abstractmethod
    def _construct_initial_state(self, *args: Any, **kwargs: Any) -> State:
        """
        Construct the initial state for the workflow based on the provided arguments.
        """
        ...

    @abstractmethod
    def _get_result(self, state: State) -> Result:
        """
        Extract the result from the state after running the workflow.
        """
        ...

    def invoke(self, *args: Any, **kwargs: Any) -> Result:
        """
        Run the workflow and return the result.
        """
        raise RuntimeError(
            "Synchronous workflow invocation is no longer supported. Use ainvoke()."
        )

    async def ainvoke(self, *args: Any, **kwargs: Any) -> Result:
        """
        Asynchronously run the workflow and return the result.
        """
        result = await self.agent.ainvoke(
            self._construct_initial_state(*args, **kwargs),
            self._graph_config(),
        )
        return self._get_result(cast(State, result))

    async def astream_events(
        self,
        *args: Any,
        handlers: dict[str, StreamEventHandler] | None = None,
        **kwargs: Any,
    ) -> Result:
        """
        Run the workflow and stream events using the provided event handler.
        """
        state = self._construct_initial_state(*args, **kwargs)
        final_state: State | None = None

        async def capture_final_state(event: StreamEvent) -> None:
            nonlocal final_state
            data = event.get("data")
            if not isinstance(data, dict):
                return
            output = data.get("output")
            if isinstance(output, dict):
                final_state = cast(State, output)

        merged_handlers = dict(handlers or {})
        existing_chain_end_handler = merged_handlers.get("on_chain_end")

        async def on_chain_end(event: StreamEvent) -> None:
            await capture_final_state(event)
            if existing_chain_end_handler is None:
                return
            res = existing_chain_end_handler(event)
            if isinstance(res, Awaitable):
                await res

        merged_handlers["on_chain_end"] = on_chain_end
        event_stream = self.agent.astream_events(
            state,
            self._graph_config(),
            version="v2",
        )
        await render_stream_events(event_stream, handlers=merged_handlers)
        return self._get_result(final_state or state)


type InputRequestType = Literal["error", "query", "warning", "other"]


class InputRequest(TypedDict):
    type: NotRequired[InputRequestType]
    message: NotRequired[str | None]


def get[T](type_: type[T], obj: dict[str, Any], key: str) -> T:
    value = obj.get(key)
    if not isinstance(value, type_):
        raise TypeError(f"Expected {type_}, got {type(value)}")
    return value


__all__ = [
    "BaseAgentState",
    "BaseGraph",
    "BaseWorkflow",
    "BaseAgent",
    "ContextCompactionSnapshot",
    "ContextCompactionStatus",
    "InputRequestType",
    "InputRequest",
    "get",
]
