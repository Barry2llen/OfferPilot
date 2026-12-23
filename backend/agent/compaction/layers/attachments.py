from __future__ import annotations

from dataclasses import replace

from langchain_core.messages import HumanMessage

from utils.chat_attachment_content import (
    ATTACHMENT_LAYOUT_KEY,
    ATTACHMENT_LAYOUT_VERSION,
    AttachmentSpan,
    attachment_content,
)

from ..errors import ContextCompactionError
from ..models import CompactedMessage, CompactionAction, CompactionContext
from ..retrieval import can_read_image_pages


class HistoricalAttachmentCompactor:
    name = "historical_attachments"

    def __init__(self, *, enabled: bool = True) -> None:
        self.enabled = enabled

    async def apply(self, context: CompactionContext) -> CompactionContext:
        enabled = self.enabled and context.request.stages.historical_attachments
        vision = can_read_image_pages(context.request.tools)
        if not enabled and (vision or not context.registry):
            return context

        # Preserve first use on capable models. Previous injections have stable read handles.
        retained: dict[tuple[str, str], list[list[str | dict]]] = {}
        actions: list[CompactionAction] = []
        rewritten: list[CompactedMessage] = []
        current = next(
            (
                e
                for e in reversed(context.entries)
                if e.kind != "summary"
                and e.sources
                and isinstance(e.rendered, HumanMessage)
            ),
            None,
        )
        for entry in reversed(context.entries):
            message = entry.rendered
            layout = (
                attachment_content(message)
                if isinstance(message, HumanMessage)
                else None
            )
            if layout is None:
                rewritten.append(entry)
                continue
            image = any(span["injection_mode"] == "image" for span in layout.spans)
            if not enabled and not image:
                rewritten.append(entry)
                continue
            if (
                context.registry
                and layout.spans
                and entry.sources
                and (entry is not current or (not vision and image))
            ):
                refs = context.registry.files.get(entry.sources[0].index, {})
                available = all(span["file_id"] in refs for span in layout.spans)
                if not available and image and not vision:
                    raise ContextCompactionError(
                        "Attachment access changed for this thread."
                    )
                if available:
                    notice = (
                        "\n[Attachment omitted. read_context_source]\n"
                        + "\n".join(f"{key}: {ref}" for key, ref in refs.items())
                    )
                    compact = str(layout.visible_block["text"]) + notice
                    if image or len(compact) < sum(len(str(b)) for b in layout.blocks):
                        rewritten.append(
                            replace(
                                entry,
                                rendered=HumanMessage(
                                    content=compact,
                                    id=message.id,
                                    additional_kwargs={
                                        "_context_files": refs,
                                        "_context_attachments": layout.refs,
                                    },
                                ),
                                kind="rewrite",
                                layer=self.name,
                            )
                        )
                        actions.append(
                            CompactionAction(
                                layer=self.name,
                                kind="rewrite",
                                sources=entry.sources,
                                reason="Recoverable checkpoint attachment.",
                            )
                        )
                        continue
            blocks: list[str | dict] = [layout.visible_block]
            spans: list[AttachmentSpan] = []
            for span in layout.spans:
                payload = layout.payload(span)
                identity = span["file_id"], span["injection_mode"]
                copies = retained.setdefault(identity, [])
                if payload in copies:
                    continue
                copies.append(payload)
                spans.append(
                    AttachmentSpan(
                        file_id=span["file_id"],
                        injection_mode=span["injection_mode"],
                        start=len(blocks),
                        end=len(blocks) + len(payload),
                    )
                )
                blocks.extend(payload)
            if len(spans) == len(layout.spans):
                rewritten.append(entry)
                continue

            rewritten.append(
                replace(
                    entry,
                    rendered=message.model_copy(
                        update={
                            "content": blocks,
                            "additional_kwargs": {
                                **message.additional_kwargs,
                                ATTACHMENT_LAYOUT_KEY: {
                                    "version": ATTACHMENT_LAYOUT_VERSION,
                                    "spans": spans,
                                },
                            },
                        }
                    ),
                    kind="rewrite",
                    layer=self.name,
                )
            )
            actions.append(
                CompactionAction(
                    layer=self.name,
                    kind="rewrite",
                    sources=entry.sources,
                    reason="Omitted exact attachment blocks already retained in the model view.",
                )
            )
        return context.with_entries(tuple(reversed(rewritten))).add_actions(
            *reversed(actions)
        )


__all__ = ["HistoricalAttachmentCompactor"]
