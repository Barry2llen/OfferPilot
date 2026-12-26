from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from schemas.chat_file import ChatAttachmentRef


class ThinkingOverride(BaseModel):
    value: str | int | None = Field(
        default=None,
        description="Temporary thinking value; null uses the provider default.",
        examples=["high"],
    )


class CompactChatRequest(BaseModel):
    selection_id: int = Field(
        gt=0, description="Current main model selection ID.", examples=[1]
    )
    thinking_override: ThinkingOverride | None = Field(
        default=None,
        description="Temporary main model thinking settings.",
        examples=[{"value": "high"}],
    )


class CompactChatResponse(BaseModel):
    changed: bool = Field(
        description="Whether a replacement handoff was committed.", examples=[True]
    )
    available_input_tokens: int = Field(
        description="Hard input budget for this selection including any thinking override.",
        examples=[98000],
    )
    auto_compact_enabled: bool = Field(
        default=True,
        description="Whether automatic history summarization is enabled.",
        examples=[True, False],
    )
    trigger_input_tokens: int = Field(
        description="Input threshold for automatic compaction.", examples=[88200]
    )
    before_tokens: int = Field(
        description="Estimated complete input after deterministic preparation.",
        examples=[90000],
    )
    after_tokens: int = Field(
        description="Estimated complete input after the operation.", examples=[17520]
    )
    revision: int = Field(
        description="Latest committed handoff revision.", examples=[3]
    )
    thread_id: str = Field(
        description="Conversation whose context was checked.",
        examples=["conversation-001"],
    )


class AIChatCommand(BaseModel):
    type: Literal["prompt", "continue", "retry", "query"] = Field(
        description=(
            "Streaming conversation command type. prompt starts new input, retry is deprecated; use the input-answer endpoint instead of "
            "resuming graph execution. query is deprecated as well."
        ),
        examples=["query"],
    )
    prompt: str | None = Field(
        default=None,
        description="Text attached to the command. The top-level prompt is used when prompt is omitted; retry and query may omit it.",
        examples=["Continue processing the resume."],
    )
    choice: Literal["firstChoice", "secondChoice", "thirdChoice", "other"] | None = (
        Field(
            default=None,
            description="User choice submitted by a query command. Required only when command.type is query.",
            examples=["firstChoice"],
        )
    )
    note: str | None = Field(
        default=None,
        description="Additional note submitted by a query command; it may be attached to any user choice.",
        examples=["I prefer the lowest-cost option first."],
    )


class AIChatRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "selection_id": 1,
                    "prompt": "请帮我总结这份简历的优势。",
                    "thread_id": "conversation-001",
                    "file_ids": ["A1B2C3"],
                }
            ]
        }
    )

    selection_id: int = Field(
        description="Model selection record ID corresponding to tb_model_selection.id.",
        examples=[1],
    )
    thinking_override: ThinkingOverride | None = Field(
        default=None, description="Temporary thinking value for this run."
    )
    prompt: str | None = Field(
        default=None,
        description="User text preserved verbatim. Optional with attachments and required for text-only requests.",
        examples=["Summarize the strengths of this resume."],
    )
    thread_id: str | None = Field(
        default=None,
        description="Conversation thread ID. Reuses a conversation when provided; the server generates a six-character ID when omitted.",
        examples=["conversation-001"],
    )
    file_ids: list[str] = Field(
        default_factory=list,
        description="File library IDs to reuse. Thread-only pasted text is excluded.",
        examples=[["A1B2C3"]],
    )


class AIChatResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "thread_id": "conversation-001",
                    "content": "这份简历的主要优势是项目经历完整、技术栈清晰。",
                },
                {
                    "thread_id": "conversation-002",
                    "content": [
                        {
                            "type": "text",
                            "text": "你好！有什么我可以帮您的吗？",
                            "index": 0,
                            "extras": {},
                        },
                        {
                            "type": "image_url",
                            "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="},
                            "index": 1,
                            "extras": {},
                        },
                    ],
                },
            ]
        }
    )

    thread_id: str = Field(
        description="Conversation thread ID used for this request.",
        examples=["conversation-001"],
    )
    content: Any = Field(
        description="Final AI response. Strings are returned as-is; structured text and image content blocks retain their JSON shape.",
        examples=[
            "这份简历的主要优势是项目经历完整、技术栈清晰。",
            [
                {
                    "type": "text",
                    "text": "你好！有什么我可以帮您的吗？",
                    "index": 0,
                    "extras": {},
                }
            ],
        ],
    )


class AIChatHistoryMessage(BaseModel):
    id: str | None = Field(
        default=None,
        description="Stable message ID for reconciling run snapshots with history.",
        examples=["message-001"],
    )
    role: str = Field(
        description="Message role. human maps to user, ai maps to assistant, and tool remains tool.",
        examples=["assistant"],
    )
    type: str = Field(
        description="LangChain message type.",
        examples=["ai"],
    )
    content: Any = Field(
        description=(
            "Message content. User messages expose the original visible text. Injected attachment "
            "bodies and model-only summaries are excluded. Web tools return source summaries "
            "with url, optional title and favicon. Failed URLs include error and may include "
            "http_status and tag. Empty search results contain a message localized "
            "to the history request. Failed media and pasted-text tool reads have "
            "status error and content localized to the history request."
        ),
        examples=["这份简历的主要优势是项目经历完整、技术栈清晰。"],
    )
    attachments: list[ChatAttachmentRef] | None = Field(
        default=None,
        description="Attachments associated with a user message. Returned only for messages with attachments.",
    )
    reasoning: str | None = Field(
        default=None,
        description=(
            "Assistant reasoning extracted from provider content blocks or reasoning_content "
            "metadata. Kept separate from the answer and rendered collapsed."
        ),
        examples=["我需要先检索最新资料。"],
    )
    reasoning_duration_ms: int | None = Field(
        default=None,
        description="Time spent generating reasoning, in milliseconds. Returned only when reasoning exists.",
        examples=[12000],
    )
    name: str | None = Field(
        default=None,
        description="Message name, usually used for tool messages or named model messages.",
        examples=["web_search_exa"],
    )
    tool_call_id: str | None = Field(
        default=None,
        description="Tool-call ID, returned only for tool messages.",
        examples=["call-001"],
    )
    status: str | None = Field(
        default=None,
        description="Tool-message status, such as success or error.",
        examples=["success"],
    )


class AIChatHistorySummary(BaseModel):
    thread_id: str = Field(
        description="Conversation thread ID.",
        examples=["conversation-001"],
    )
    title: str = Field(
        description="Conversation title, using a truncated first user message by default.",
        examples=["请帮我总结这份简历的优势。"],
    )
    last_message_preview: str = Field(
        description="Preview of the last message.",
        examples=["这份简历的主要优势是项目经历完整、技术栈清晰。"],
    )
    message_count: int = Field(
        description="Number of messages in the latest checkpoint.",
        examples=[2],
    )
    attachment_count: int = Field(
        default=0,
        description="Number of unique attachments associated with the current thread.",
        examples=[1],
    )
    requires_image_input: bool = Field(
        default=False,
        description="Legacy indicator of image-mode attachment links. Native delivery depends on current model capabilities and attachment limits.",
        examples=[True],
    )
    context_compacted: bool = Field(
        default=False,
        description="Whether a reusable automatic or manual handoff has been committed for this thread.",
        examples=[True],
    )
    updated_at: datetime = Field(
        description="Creation time of the latest conversation checkpoint.",
        examples=["2026-04-25T20:00:00"],
    )


class AIChatHistoryListResponse(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "items": [
                        {
                            "thread_id": "conversation-001",
                            "title": "请帮我总结这份简历的优势。",
                            "last_message_preview": "这份简历的主要优势是项目经历完整、技术栈清晰。",
                            "message_count": 2,
                            "attachment_count": 1,
                            "requires_image_input": True,
                            "context_compacted": True,
                            "updated_at": "2026-04-25T20:00:00",
                        }
                    ],
                    "limit": 20,
                    "offset": 0,
                }
            ]
        }
    )

    items: list[AIChatHistorySummary] = Field(
        description="Conversation-history summaries ordered by most recent update.",
    )
    limit: int = Field(
        description="Page size for this query.",
        examples=[20],
    )
    offset: int = Field(
        description="Page offset for this query.",
        examples=[0],
    )


class AIChatHistoryDetailResponse(AIChatHistorySummary):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "thread_id": "conversation-001",
                    "title": "请帮我总结这份简历的优势。",
                    "last_message_preview": "这份简历的主要优势是项目经历完整、技术栈清晰。",
                    "message_count": 2,
                    "attachment_count": 1,
                    "requires_image_input": False,
                    "context_compacted": True,
                    "updated_at": "2026-04-25T20:00:00",
                    "messages": [
                        {
                            "role": "user",
                            "type": "human",
                            "content": "请帮我总结这份简历的优势。",
                            "attachments": [
                                {
                                    "file_id": "A1B2C3",
                                    "original_filename": "resume.pdf",
                                    "media_type": "application/pdf",
                                    "injection_mode": "image",
                                }
                            ],
                        },
                        {
                            "role": "assistant",
                            "type": "ai",
                            "content": "这份简历的主要优势是项目经历完整、技术栈清晰。",
                        },
                    ],
                }
            ]
        }
    )

    messages: list[AIChatHistoryMessage] = Field(
        description="Complete message list saved in the latest checkpoint for the current conversation.",
    )


class AIChatStreamRequest(BaseModel):
    model_config = ConfigDict(
        json_schema_extra={
            "examples": [
                {
                    "selection_id": 1,
                    "prompt": "请帮我总结这份简历的优势。",
                    "thread_id": "conversation-001",
                    "file_ids": ["A1B2C3"],
                },
                {
                    "selection_id": 1,
                    "thread_id": "conversation-001",
                    "command": {"type": "retry"},
                },
                {
                    "selection_id": 1,
                    "thread_id": "conversation-001",
                    "command": {
                        "type": "query",
                        "choice": "firstChoice",
                        "note": "按推荐方案继续。",
                    },
                },
            ]
        }
    )

    selection_id: int = Field(
        description="Model selection record ID corresponding to tb_model_selection.id.",
        examples=[1],
    )
    thinking_override: ThinkingOverride | None = Field(
        default=None, description="Temporary thinking value for this run."
    )
    prompt: str | None = Field(
        default=None,
        description="User text preserved verbatim. Optional with attachments.",
        examples=["Summarize the strengths of this resume."],
    )
    thread_id: str | None = Field(
        default=None,
        description="Omit to generate a six-character conversation ID. Legacy retry/query commands are rejected; answers require a run_id and request_id.",
        examples=["conversation-001"],
    )
    file_ids: list[str] = Field(
        default_factory=list,
        description="File library IDs to reuse. Thread-only pasted text is excluded.",
        examples=[["A1B2C3"]],
    )
    command: AIChatCommand | None = Field(
        default=None,
        description="Prompt command. Legacy retry/query values are parsed only to return a migration error; submit answers to the run input endpoint.",
        examples=[
            {
                "type": "query",
                "choice": "firstChoice",
                "note": "Continue with the recommended option.",
            }
        ],
    )

    @model_validator(mode="after")
    def validate_stream_command(self) -> "AIChatStreamRequest":
        command_type = self.command.type if self.command else "prompt"

        if command_type in {"retry", "query"}:
            if not self.thread_id:
                raise ValueError(
                    f"thread_id is required when command.type is {command_type}"
                )
            if command_type == "query" and self.command and self.command.choice is None:
                raise ValueError("choice is required when command.type is query")
            return self

        return self


__all__ = [
    "AIChatCommand",
    "AIChatHistoryDetailResponse",
    "AIChatHistoryListResponse",
    "AIChatHistoryMessage",
    "AIChatHistorySummary",
    "AIChatRequest",
    "AIChatResponse",
    "AIChatStreamRequest",
    "ThinkingOverride",
]
