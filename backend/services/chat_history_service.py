import json
from collections.abc import Mapping
from typing import Any

from langchain_core.messages import BaseMessage

from agent.checkpointers import DatabaseCheckpointer
from db.models import GraphCheckpointORM
from db.repositories import ChatThreadFileRepository, CheckpointRepository
from schemas.ai import (
    AIChatHistoryDetailResponse,
    AIChatHistoryListResponse,
    AIChatHistoryMessage,
    AIChatHistorySummary,
)
from schemas.chat_file import ChatAttachmentRef
from utils.i18n import DEFAULT_LOCALE, Locale
from utils.message_content import extract_message_reasoning, extract_text_content
from utils.tool_outputs import (
    ANALYSIS_TOOL_NAMES,
    QUERY_TOOL_NAME,
    summarize_tool_output,
)


class ChatHistoryService:
    """Read chat history from the latest LangGraph checkpoint per thread."""

    _ROLE_BY_MESSAGE_TYPE = {
        "human": "user",
        "ai": "assistant",
        "tool": "tool",
    }

    def __init__(
        self,
        repository: CheckpointRepository,
        checkpointer: DatabaseCheckpointer,
        thread_file_repository: ChatThreadFileRepository | None = None,
    ) -> None:
        self._repository = repository
        self._checkpointer = checkpointer
        self._thread_file_repository = thread_file_repository

    def list_histories(
        self,
        *,
        limit: int,
        offset: int,
    ) -> AIChatHistoryListResponse:
        rows = self._repository.list_latest_checkpoints_by_thread(
            limit=limit,
            offset=offset,
        )
        return AIChatHistoryListResponse(
            items=[self._to_summary(row) for row in rows],
            limit=limit,
            offset=offset,
        )

    def get_history(
        self, thread_id: str, *, locale: Locale = DEFAULT_LOCALE
    ) -> AIChatHistoryDetailResponse | None:
        row = self._repository.get_checkpoint(thread_id, "")
        if row is None:
            return None

        checkpoint_state = self._get_checkpoint_state(row.thread_id)
        messages = self._messages_from_state(checkpoint_state)
        normalized_messages = [
            self._to_history_message(message, locale=locale) for message in messages
        ]
        summary = self._build_summary(
            row,
            messages,
            self._thread_file_repository,
            context_compacted=self._has_auto_compacted_context(checkpoint_state),
        )
        return AIChatHistoryDetailResponse(
            **summary.model_dump(),
            messages=normalized_messages,
        )

    def delete_history(self, thread_id: str) -> bool:
        row = self._repository.get_checkpoint(thread_id, "")
        if row is None:
            return False

        self._repository.delete_thread(thread_id)
        return True

    def _to_summary(self, row: GraphCheckpointORM) -> AIChatHistorySummary:
        checkpoint_state = self._get_checkpoint_state(row.thread_id)
        messages = self._messages_from_state(checkpoint_state)
        return self._build_summary(
            row,
            messages,
            self._thread_file_repository,
            context_compacted=self._has_auto_compacted_context(checkpoint_state),
        )

    def _get_checkpoint_state(self, thread_id: str) -> dict[str, Any]:
        checkpoint_tuple = self._checkpointer.get_tuple(
            {"configurable": {"thread_id": thread_id}}
        )
        if checkpoint_tuple is None:
            return {}

        channel_values = checkpoint_tuple.checkpoint.get("channel_values", {})
        return channel_values if isinstance(channel_values, dict) else {}

    @staticmethod
    def _messages_from_state(state: Mapping[str, Any]) -> list[Any]:
        messages = state.get("messages")
        return messages if isinstance(messages, list) else []

    @staticmethod
    def _build_summary(
        row: GraphCheckpointORM,
        messages: list[Any],
        thread_file_repository: ChatThreadFileRepository | None = None,
        *,
        context_compacted: bool = False,
    ) -> AIChatHistorySummary:
        attachment_count = (
            thread_file_repository.count_by_thread(row.thread_id)
            if thread_file_repository is not None
            else 0
        )
        requires_image_input = (
            thread_file_repository.has_image_mode(row.thread_id)
            if thread_file_repository is not None
            else False
        )
        return AIChatHistorySummary(
            thread_id=row.thread_id,
            title=ChatHistoryService._build_title(row.thread_id, messages),
            last_message_preview=ChatHistoryService._truncate(
                ChatHistoryService._message_text(messages[-1]), 80
            )
            if messages
            else "",
            message_count=len(messages),
            attachment_count=attachment_count,
            requires_image_input=requires_image_input,
            context_compacted=context_compacted,
            updated_at=row.created_at,
        )

    @staticmethod
    def _has_auto_compacted_context(state: Mapping[str, Any]) -> bool:
        snapshot = state.get("context_compaction")
        return isinstance(snapshot, Mapping) and snapshot.get("auto_compacted") is True

    @staticmethod
    def _build_title(thread_id: str, messages: list[Any]) -> str:
        for message in messages:
            if ChatHistoryService._message_type(message) == "human":
                title = ChatHistoryService._truncate(
                    ChatHistoryService._message_text(message).strip(), 40
                )
                if title:
                    return title
        return thread_id

    @staticmethod
    def _to_history_message(
        message: Any, *, locale: Locale = DEFAULT_LOCALE
    ) -> AIChatHistoryMessage:
        message_type = ChatHistoryService._message_type(message)
        message_name = ChatHistoryService._message_attr(message, "name")
        content = ChatHistoryService._message_content(message)
        if message_type == "human":
            display_content = ChatHistoryService._message_display_content(message)
            if display_content is not None:
                content = display_content
        reasoning = ChatHistoryService._message_reasoning_content(message)
        if (
            message_type == "ai"
            and not ChatHistoryService._has_display_content(content)
            and reasoning
        ):
            content = ""

        if message_type == "tool" and message_name is not None:
            tool_output = (
                message
                if str(message_name) in {"shell", QUERY_TOOL_NAME, *ANALYSIS_TOOL_NAMES}
                or (
                    isinstance(getattr(message, "artifact", None), dict)
                    and message.artifact.get("error") == "user_denied"
                )
                else content
            )
            content = summarize_tool_output(
                str(message_name), tool_output, locale=locale
            )

        payload: dict[str, Any] = {
            "role": ChatHistoryService._ROLE_BY_MESSAGE_TYPE.get(
                message_type, message_type
            ),
            "type": message_type,
            "content": ChatHistoryService._jsonable(content),
        }
        attachments = ChatHistoryService._message_attachments(message)
        if attachments:
            payload["attachments"] = [
                item.model_dump(mode="json") for item in attachments
            ]
        if reasoning:
            payload["reasoning"] = reasoning
            reasoning_duration_ms = ChatHistoryService._message_reasoning_duration_ms(
                message
            )
            if reasoning_duration_ms is not None:
                payload["reasoning_duration_ms"] = reasoning_duration_ms
        for attr in ("id", "name", "tool_call_id", "status"):
            value = ChatHistoryService._message_attr(message, attr)
            if value is not None:
                payload[attr] = str(value)
        return AIChatHistoryMessage(**payload)

    @staticmethod
    def _message_type(message: Any) -> str:
        if isinstance(message, BaseMessage):
            return message.type
        if isinstance(message, dict):
            return str(message.get("type") or "message")
        return "message"

    @staticmethod
    def _message_content(message: Any) -> Any:
        if isinstance(message, BaseMessage):
            return message.content
        if isinstance(message, dict) and "content" in message:
            return message["content"]
        return message

    @staticmethod
    def _message_attr(message: Any, attr: str) -> Any:
        if isinstance(message, BaseMessage):
            return getattr(message, attr, None)
        if isinstance(message, dict):
            return message.get(attr)
        return None

    @staticmethod
    def _message_reasoning_content(message: Any) -> str:
        reasoning = extract_message_reasoning(message)
        return reasoning if reasoning.strip() else ""

    @staticmethod
    def _message_display_content(message: Any) -> str | None:
        additional_kwargs = ChatHistoryService._message_attr(
            message, "additional_kwargs"
        )
        if not isinstance(additional_kwargs, dict):
            return None

        display_content = additional_kwargs.get("display_content")
        if isinstance(display_content, str):
            return display_content
        return None

    @staticmethod
    def _message_attachments(message: Any) -> list[ChatAttachmentRef]:
        additional_kwargs = ChatHistoryService._message_attr(
            message, "additional_kwargs"
        )
        if not isinstance(additional_kwargs, dict):
            return []

        attachments = additional_kwargs.get("attachments")
        if not isinstance(attachments, list):
            return []

        normalized: list[ChatAttachmentRef] = []
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            try:
                normalized.append(ChatAttachmentRef(**attachment))
            except Exception:
                continue
        return normalized

    @staticmethod
    def _message_reasoning_duration_ms(message: Any) -> int | None:
        additional_kwargs = ChatHistoryService._message_attr(
            message, "additional_kwargs"
        )
        if not isinstance(additional_kwargs, dict):
            return None

        duration_ms = additional_kwargs.get("reasoning_duration_ms")
        if isinstance(duration_ms, bool):
            return None
        if isinstance(duration_ms, int) and duration_ms >= 0:
            return duration_ms
        if isinstance(duration_ms, float) and duration_ms >= 0:
            return round(duration_ms)
        return None

    @staticmethod
    def _has_display_content(content: Any) -> bool:
        if isinstance(content, str):
            return bool(content.strip())
        if isinstance(content, list | tuple):
            return len(content) > 0
        return content is not None

    @staticmethod
    def _message_text(message: Any) -> str:
        if (
            ChatHistoryService._message_type(message) == "tool"
            and ChatHistoryService._message_attr(message, "name") in ANALYSIS_TOOL_NAMES
        ):
            result = summarize_tool_output(
                str(ChatHistoryService._message_attr(message, "name")), message
            )
            if isinstance(result, dict) and isinstance(result.get("error"), str):
                return result["error"]
        display_content = ChatHistoryService._message_display_content(message)
        if display_content is not None:
            return display_content

        content = ChatHistoryService._message_content(message)
        text = ChatHistoryService._content_text(content)
        if text:
            return text
        reasoning = ChatHistoryService._message_reasoning_content(message)
        if reasoning:
            return reasoning
        return json.dumps(ChatHistoryService._jsonable(content), ensure_ascii=False)

    @staticmethod
    def _content_text(content: Any) -> str:
        return extract_text_content(content)

    @staticmethod
    def _jsonable(value: Any) -> Any:
        if isinstance(value, BaseMessage):
            return ChatHistoryService._to_history_message(value).model_dump(
                exclude_none=True
            )
        if isinstance(value, dict):
            return {
                str(key): ChatHistoryService._jsonable(item)
                for key, item in value.items()
            }
        if isinstance(value, list | tuple):
            return [ChatHistoryService._jsonable(item) for item in value]

        try:
            json.dumps(value)
        except TypeError:
            return str(value)
        return value

    @staticmethod
    def _truncate(value: str, limit: int) -> str:
        return value[:limit]


__all__ = ["ChatHistoryService"]
