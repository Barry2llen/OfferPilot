from __future__ import annotations

from collections.abc import Mapping
from typing import TypedDict

from langchain_core.messages import HumanMessage

from utils.logger import logger

from ..models import CompactedMessage, CompactionAction, CompactionContext


class _AttachmentReference(TypedDict):
    file_id: str
    filename: str
    injection_mode: str


class HistoricalAttachmentCompactor:
    name = "historical_attachments"

    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled

    @staticmethod
    def _valid_attachments(value: object) -> list[_AttachmentReference] | None:
        if not isinstance(value, list) or not value:
            return None

        normalized: list[_AttachmentReference] = []
        for item in value:
            if not isinstance(item, Mapping):
                return None
            file_id = item.get("file_id")
            filename = item.get("original_filename") or item.get("filename")
            injection_mode = item.get("injection_mode") or item.get("mode")
            if not (
                isinstance(file_id, str)
                and file_id.strip()
                and isinstance(filename, str)
                and filename.strip()
                and isinstance(injection_mode, str)
                and injection_mode.strip()
            ):
                return None
            normalized.append(
                {
                    "file_id": file_id,
                    "filename": filename,
                    "injection_mode": injection_mode,
                }
            )
        return normalized

    @staticmethod
    def _content_preview(content: object) -> str:
        if isinstance(content, str):
            return content[:800]
        if not isinstance(content, list):
            return ""

        for block in content:
            if isinstance(block, str) and block.strip():
                return block[:800]
            if not isinstance(block, Mapping):
                continue
            if block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str) and text.strip():
                    return text[:800]
        return ""

    @staticmethod
    def _attachment_reference_view(
        message: HumanMessage,
        attachments: list[_AttachmentReference],
    ) -> str:
        display_content = message.additional_kwargs.get("display_content")
        visible_text = (
            display_content
            if isinstance(display_content, str) and display_content.strip()
            else HistoricalAttachmentCompactor._content_preview(message.content)
        )
        visible_text = visible_text.strip()[:800]
        if not visible_text:
            visible_text = "No visible user text was provided."

        references = "\n".join(
            f"- {item['file_id']} ({item['filename']}, mode={item['injection_mode']})"
            for item in attachments
        )
        return (
            "[Historical attachment context compacted]\n\n"
            "User message at that time:\n"
            f"{visible_text}\n\n"
            "Attachment references:\n"
            f"{references}\n\n"
            "Full attachment content is not repeated in this model context."
        )

    async def apply(self, context: CompactionContext) -> CompactionContext:
        if not self.enabled:
            logger.debug(
                lambda: "Historical attachment compaction skipped: layer disabled."
            )
            return context

        actions: list[CompactionAction] = []
        rewritten_entries: list[CompactedMessage] = []
        attachment_messages = 0
        protected_skips = 0
        invalid_or_missing_skips = 0
        already_compacted_skips = 0

        logger.debug(
            lambda: (
                "Historical attachment compaction started: "
                f"entries={len(context.entries)}."
            )
        )

        for entry in context.entries:
            message = entry.rendered
            if (
                not isinstance(message, HumanMessage)
                or (
                    attachments := self._valid_attachments(
                        message.additional_kwargs.get("attachments")
                    )
                )
                is None
            ):
                invalid_or_missing_skips += 1
                rewritten_entries.append(entry)
                continue
            attachment_messages += 1
            if entry.protected:
                protected_skips += 1
                rewritten_entries.append(entry)
                continue

            if isinstance(message.content, str) and message.content.startswith(
                "[Historical attachment context compacted]"
            ):
                already_compacted_skips += 1
                rewritten_entries.append(entry)
                continue

            rewritten_entries.append(
                CompactedMessage(
                    rendered=message.model_copy(
                        update={
                            "content": self._attachment_reference_view(
                                message, attachments
                            )
                        }
                    ),
                    sources=entry.sources,
                    kind="rewrite",
                    layer=self.name,
                    protected=entry.protected,
                )
            )
            actions.append(
                CompactionAction(
                    layer=self.name,
                    kind="rewrite",
                    sources=entry.sources,
                    reason=(
                        "Replaced historical attachment bodies with deterministic file references."
                    ),
                )
            )
            attachment_count = len(attachments)
            logger.debug(
                lambda: (
                    "Historical attachment context compacted: "
                    f"source_indexes={[source.index for source in entry.sources]}, "
                    f"attachment_count={attachment_count}."
                )
            )

        logger.debug(
            lambda: (
                "Historical attachment compaction finished: "
                f"attachment_messages={attachment_messages}, rewritten={len(actions)}, "
                f"protected_skips={protected_skips}, "
                f"invalid_or_missing_skips={invalid_or_missing_skips}, "
                f"already_compacted_skips={already_compacted_skips}."
            )
        )
        return context.with_entries(tuple(rewritten_entries)).add_actions(*actions)


__all__ = ["HistoricalAttachmentCompactor"]
