from __future__ import annotations

import json
from collections.abc import Sequence
from math import ceil
from typing import Any, override

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from langchain_core.tools import BaseTool
from langchain_core.utils.function_calling import convert_to_openai_tool

from agent.nodes.wrappers import model_tool

from .protocols import TokenCounter, ToolSchema

_IMAGE_BLOCKS = {"image", "image_url", "input_image"}
_TOKENS_PER_IMAGE = 2_048


class ApproximateTokenCounter(TokenCounter):
    """Estimate serialized inputs, plus a fixed allowance per image and message."""

    @staticmethod
    def wire_tokens(value: Any) -> int:
        encoded = json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        return ceil(len(encoded.encode("utf-8", errors="surrogatepass")) / 3)

    @staticmethod
    def tool_schemas(tools: Sequence[ToolSchema]) -> tuple[dict[str, Any], ...]:
        return tuple(
            convert_to_openai_tool(model_tool(tool))
            if isinstance(tool, BaseTool)
            else tool
            for tool in tools
        )

    @staticmethod
    def _message_tokens(message: BaseMessage) -> int:
        content = message.content
        image_tokens = 0
        if isinstance(content, list):
            blocks: list[str | dict[str, Any]] = []
            for block in content:
                if isinstance(block, dict) and block.get("type") in _IMAGE_BLOCKS:
                    image_tokens += _TOKENS_PER_IMAGE
                    blocks.append({"type": block["type"]})
                else:
                    blocks.append(block)
            content = blocks

        wire: dict[str, Any] = {"role": message.type, "content": content}
        if message.name:
            wire["name"] = message.name
        if isinstance(message, AIMessage):
            if message.tool_calls:
                wire["tool_calls"] = message.tool_calls
            for key in (
                "reasoning_content",
                "__gemini_function_call_thought_signatures__",
                "function_call",
                "reasoning",
                "tool_outputs",
                "refusal",
                "__openai_function_call_ids__",
            ):
                if key in message.additional_kwargs:
                    wire[key] = message.additional_kwargs[key]
        elif isinstance(message, ToolMessage):
            wire["tool_call_id"] = message.tool_call_id
            wire["status"] = message.status

        return ApproximateTokenCounter.wire_tokens(wire) + image_tokens + 3

    @override
    async def acount(
        self,
        *,
        system_prompts: Sequence[BaseMessage],
        messages: Sequence[BaseMessage],
        tools: Sequence[ToolSchema],
    ) -> int:
        tool_tokens = self.wire_tokens(self.tool_schemas(tools)) if tools else 0
        return tool_tokens + sum(
            self._message_tokens(message) for message in (*system_prompts, *messages)
        )


__all__ = ["ApproximateTokenCounter"]
