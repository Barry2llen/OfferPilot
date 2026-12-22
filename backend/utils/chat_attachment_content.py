"""Describe the model content blocks written by chat attachment ingestion."""

from dataclasses import dataclass
from pathlib import Path
from typing import TypedDict

from langchain_core.messages import BaseMessage, HumanMessage

from utils.chat_media import IMAGE_TYPES

ATTACHMENT_LAYOUT_KEY = "_offerpilot_attachment_layout"
ATTACHMENT_LAYOUT_VERSION = 1


class AttachmentSpan(TypedDict):
    file_id: str
    injection_mode: str
    start: int
    end: int


class AttachmentReference(TypedDict):
    file_id: str
    original_filename: str
    injection_mode: str


@dataclass(frozen=True, slots=True)
class AttachmentContent:
    prompt: str
    visible_block: dict
    blocks: list[str | dict]
    spans: list[AttachmentSpan]
    refs: tuple[AttachmentReference, ...]

    def payload(self, span: AttachmentSpan) -> list[str | dict]:
        return self.blocks[span["start"] : span["end"]]


def visible_attachment_prompt(prompt: str, reference_lines: list[str]) -> str:
    references = "\n".join(reference_lines)
    return f"{prompt or '请分析这些附件内容。'}\n\n[附件引用]\n{references}"


def attachment_content(message: HumanMessage) -> AttachmentContent | None:
    """Use a server-written layout only when it accounts for every content block."""
    metadata = message.additional_kwargs
    layout = metadata.get(ATTACHMENT_LAYOUT_KEY)
    blocks = message.content
    prompt = metadata.get("display_content")
    refs = metadata.get("attachments")
    if (
        not isinstance(blocks, list)
        or not blocks
        or not isinstance(prompt, str)
        or not isinstance(refs, list)
        or not refs
    ):
        return None

    identities: set[tuple[str, str]] = set()
    lines: list[str] = []
    references: list[AttachmentReference] = []
    for ref in refs:
        if not isinstance(ref, dict):
            return None
        file_id = ref.get("file_id")
        filename = ref.get("original_filename")
        mode = ref.get("injection_mode")
        if (
            not isinstance(file_id, str)
            or not isinstance(filename, str)
            or mode not in ("text", "ocr_text", "image", "media", "paste")
        ):
            return None
        identities.add((file_id, mode))
        lines.append(f"- {file_id} ({filename}, mode={mode})")
        references.append(
            AttachmentReference(
                file_id=file_id,
                original_filename=filename,
                injection_mode=mode,
            )
        )

    visible_block = blocks[0]
    if not isinstance(visible_block, dict) or visible_block != {
        "type": "text",
        "text": visible_attachment_prompt(prompt, lines),
    }:
        return None

    if ATTACHMENT_LAYOUT_KEY not in metadata:
        return _legacy_content(prompt, visible_block, blocks, references)
    if (
        not isinstance(layout, dict)
        or layout.get("version") != ATTACHMENT_LAYOUT_VERSION
        or not isinstance(layout.get("spans"), list)
    ):
        return None

    cursor = 1
    spans: list[AttachmentSpan] = []
    for span in layout["spans"]:
        if not isinstance(span, dict):
            return None
        file_id = span.get("file_id")
        mode = span.get("injection_mode")
        start, end = span.get("start"), span.get("end")
        if (
            not isinstance(file_id, str)
            or not isinstance(mode, str)
            or mode in ("media", "paste")
            or (file_id, mode) not in identities
            or type(start) is not int
            or type(end) is not int
            or start != cursor
            or not start < end <= len(blocks)
        ):
            return None
        block_type = "image_url" if mode == "image" else "text"
        if any(
            not isinstance(block, dict) or block.get("type") != block_type
            for block in blocks[start:end]
        ):
            return None
        spans.append(
            AttachmentSpan(file_id=file_id, injection_mode=mode, start=start, end=end)
        )
        cursor = end
    if cursor != len(blocks):
        return None
    return AttachmentContent(prompt, visible_block, blocks, spans, tuple(references))


def _legacy_content(
    prompt: str,
    visible: dict,
    blocks: list[str | dict],
    refs: list[AttachmentReference],
) -> AttachmentContent | None:
    """Read the pre-layout format only after validating its exact visible header.

    Text has a file-specific header. Old image blocks lack IDs, so never guess
    an association when a reused picture or a multipage document is ambiguous.
    """
    images = [ref for ref in refs if ref["injection_mode"] == "image"]
    image_count = sum(
        isinstance(b, dict) and b.get("type") == "image_url" for b in blocks
    )
    single_pages = all(
        Path(r["original_filename"]).suffix.lower() in IMAGE_TYPES for r in images
    )
    if image_count and (not images or (len(images) > 1 and not single_pages)):
        return None
    cursor = 1
    spans: list[AttachmentSpan] = []
    for ref in refs:
        if cursor >= len(blocks):
            break
        mode, file_id = ref["injection_mode"], ref["file_id"]
        start = cursor
        block = blocks[cursor]
        if not isinstance(block, dict):
            return None
        if mode == "image":
            if image_count and single_pages and len(images) != image_count:
                # Only the authorized originals can disambiguate reused pictures.
                if len(images) == len(refs) and image_count == len(blocks) - 1:
                    return AttachmentContent(
                        prompt, visible, [visible], [], tuple(refs)
                    )
                return None
            if block.get("type") != "image_url":
                continue
            cursor += 1 if single_pages else image_count
            if any(
                not isinstance(b, dict) or b.get("type") != "image_url"
                for b in blocks[start:cursor]
            ):
                return None
        elif mode in ("text", "ocr_text"):
            label = "OCR 文本" if mode == "ocr_text" else "文本内容"
            prefix = f"[附件 {file_id} | {ref['original_filename']} | {label}]\n"
            if block.get("type") != "text" or not str(block.get("text")).startswith(
                prefix
            ):
                continue
            cursor += 1
        else:
            return None
        spans.append(
            AttachmentSpan(
                file_id=file_id, injection_mode=mode, start=start, end=cursor
            )
        )
    if cursor != len(blocks):
        return None
    return AttachmentContent(prompt, visible, blocks, spans, tuple(refs))


def media_references_only(message: BaseMessage) -> BaseMessage:
    """Drop legacy picture payloads in the working copy before budgeting.

    The registry keeps the original checkpoint spans available for retrieval.
    Unrelated text, including text files attached to the same message, stays intact.
    """
    if not isinstance(message, HumanMessage):
        return message
    layout = attachment_content(message)
    if not layout:
        return message
    if not layout.spans:
        return (
            message
            if layout.blocks is message.content
            else message.model_copy(update={"content": layout.blocks})
        )
    pictures = {
        ref["file_id"]
        for ref in layout.refs
        if Path(ref["original_filename"]).suffix.lower() in IMAGE_TYPES
    }
    if not pictures:
        return message
    blocks: list[str | dict] = [layout.visible_block]
    spans: list[AttachmentSpan] = []
    for span in layout.spans:
        if span["file_id"] in pictures:
            continue
        start = len(blocks)
        blocks.extend(layout.payload(span))
        spans.append({**span, "start": start, "end": len(blocks)})
    return message.model_copy(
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
    )
