import asyncio

from langchain.tools import BaseTool
from langgraph.config import get_config

from agent.base import GraphRuntime
from agent.tools.base import ToolsBuilder
from agent.tools.shell import shell_tool
from schemas.config import Config
from services.shell import LocalShellExecutor, ShellInfo

from ...tools.analysis import AnalysisToolDependencies, get_analysis_tools
from .state import State


async def get_all_tools(
    config: Config | None = None,
) -> list[BaseTool]:
    from ...tools import get_all_tools as get_agent_tools

    return await get_agent_tools(config=config)


def with_host_shell(tools: list[BaseTool], config: Config) -> ToolsBuilder[State]:
    """Bind the application executor to each request's server-side thread."""
    executor: LocalShellExecutor | None = None
    detection = asyncio.Lock()

    async def build(runtime: GraphRuntime[State]) -> tuple[BaseTool, ...]:
        nonlocal executor
        thread = runtime.additional_keywords.get("thread_id") or get_config().get(
            "configurable", {}
        ).get("thread_id")
        if not thread:
            return tuple(tools)
        async with detection:
            if executor is None:
                info = await asyncio.to_thread(ShellInfo.detect)
                executor = LocalShellExecutor(info, config.shell_output_bytes)
        runtime.additional_keywords["shell_metadata"] = (
            "\nHost: " + executor.info.describe(str(thread))
        )
        return (*tools, shell_tool(executor, str(thread)))

    return build


def get_analysis_tools_for_supervisor(
    dependencies: AnalysisToolDependencies,
) -> list[BaseTool]:
    return get_analysis_tools(dependencies)


__all__ = [
    "with_host_shell",
    "get_all_tools",
    "get_analysis_tools_for_supervisor",
]
