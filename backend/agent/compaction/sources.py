"""Build an ephemeral, thread-local index over checkpoint evidence."""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Sequence
from copy import copy
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from db.engine import DatabaseManager
from db.repositories import (
    ChatThreadFileRepository,
    JobDescriptionAnalysisRepository,
    ResumeExtractionRepository,
)
from utils.chat_attachment_content import AttachmentContent, attachment_content
from utils.message_content import extract_text_content

RETRIEVAL_NAMES = {"list_context_sources", "read_context_source"}
_SECRET = re.compile(
    r"""(?ix)(?:["']?(?:api[_-]?key|authorization|password|cookie|secret|access[_-]?token|refresh[_-]?token|token|client[_-]?secret|credentials?|private[_-]?key)["']?\s*[:=]\s*(?:"(?:\\.|[^"\\])*"|'[^']*'|[^\n,}]+)|bearer\s+\S+|sk-[\w-]{10,}|://[^/\s]+:[^/\s]+@)"""
)


def encode(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="surrogatepass")).hexdigest()


@dataclass(frozen=True, slots=True)
class ContextSourceRef:
    ref: str
    kind: str
    version: str
    label: str
    text: str
    file_id: str | None = None
    resource_id: int | None = None
    mode: str | None = None


def _freeze(value: Any) -> object:
    # Preserve scalar types (True != 1 here) and share immutable strings, including
    # large file blocks. Never retain mutable containers as comparison keys.
    if isinstance(value, dict):
        return tuple((k, _freeze(v)) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return (type(value), tuple(_freeze(v) for v in value))
    if isinstance(value, float):
        return (float, value.hex())
    if isinstance(value, (str, int, bytes, bool, type(None))):
        return (type(value), value)
    raise TypeError("Requires canonical serialization.")


def _signature(message: BaseMessage) -> object:
    try:
        return (type(message), _freeze(vars(message)), _freeze(message.model_extra))
    except TypeError:
        # E.g. datetimes or provider models. Compare the full serialized value.
        return (type(message), fingerprint(encode(message.model_dump(mode="json"))))


class SourceRegistry:
    def __init__(
        self, database: DatabaseManager, thread: str, messages: Sequence[BaseMessage]
    ) -> None:
        self.database = database
        self.thread = thread
        self._texts: dict[str, str] = {}
        self.origins: dict[str, int] = {}
        self.sources: dict[str, ContextSourceRef] = {}
        self.by_message: dict[int, list[str]] = defaultdict(list)
        self.user_files: dict[str, dict[str, str]] = {}
        self.files: dict[int, dict[str, str]] = {}
        self.prefixes = [fingerprint(thread)]
        self.latest: dict[tuple[str, str], str] = {}
        self.keys: list[object] = []
        self.payload_indexes: list[int] = []
        self.indexed_bytes = 0
        self.scope = (
            self.authorization()
            if any(
                isinstance(m, HumanMessage) and attachment_content(m) for m in messages
            )
            else set()
        )
        self._extend(messages)

    def authorization(self) -> set[tuple[str, str]]:
        with self.database.session_scope() as session:
            return {
                (row.file_id, row.injection_mode)
                for row in ChatThreadFileRepository(session).list_by_thread(self.thread)
            }

    def matches(self, messages: Sequence[BaseMessage]) -> bool:
        return len(messages) >= len(self.keys) and all(
            key == _signature(messages[i]) for i, key in enumerate(self.keys)
        )

    def still_current(self, messages: Sequence[BaseMessage]) -> bool:
        """Recheck candidate inputs after generation, including live file grants."""
        return (
            len(messages) == len(self.keys)
            and self.matches(messages)
            and (not self.files or self.scope == self.authorization())
        )

    def appended(self, messages: Sequence[BaseMessage]) -> SourceRegistry | None:
        if not self.matches(messages):
            return None
        tail = messages[len(self.keys) :]
        scope = self.scope
        if self.files or any(
            isinstance(m, HumanMessage) and attachment_content(m) for m in tail
        ):
            scope = self.authorization()
            if self.files and scope != self.scope:
                return None
        if not tail:
            return self
        # Published indexes remain stable for in-flight tools. Only new buckets mutate.
        result = copy(self)
        result.scope = scope
        result._texts = self._texts.copy()
        result.origins = self.origins.copy()
        result.sources = self.sources.copy()
        result.by_message = self.by_message.copy()
        result.user_files = self.user_files.copy()
        result.files = self.files.copy()
        result.latest = self.latest.copy()
        result.prefixes = self.prefixes.copy()
        result.keys = self.keys.copy()
        result.payload_indexes = self.payload_indexes.copy()
        result._extend(tail)
        return result

    def _extend(self, messages: Sequence[BaseMessage]) -> None:
        for i, message in enumerate(messages, len(self.keys)):
            self.keys.append(_signature(message))
            if (
                isinstance(message.content, list)
                or message.additional_kwargs.get("attachments")
                or isinstance(message, SystemMessage)
            ):
                self.payload_indexes.append(i)
            layout = (
                attachment_content(message)
                if isinstance(message, HumanMessage)
                else None
            )
            if isinstance(message, HumanMessage):
                self._user(i, message, layout, self.scope, self.latest)
            elif isinstance(message, AIMessage):
                if text := extract_text_content(message.content):
                    self._add(i, message, "assistant", text)
                for call in message.tool_calls:
                    if call["name"] not in RETRIEVAL_NAMES:
                        self._add(i, message, "call", encode(call), call["name"])
            elif (
                isinstance(message, ToolMessage) and message.name not in RETRIEVAL_NAMES
            ):
                self._tool(i, message)
            elif (
                isinstance(message, ToolMessage)
                and message.name == "read_context_source"
            ):
                try:
                    page = json.loads(str(message.content))
                except (ValueError, RecursionError):
                    page = None
                if (
                    isinstance(page, dict)
                    and isinstance(ref := page.get("ref"), str)
                    and ref in self.sources
                    and page.get("version") == self.sources[ref].version
                ):
                    self.by_message[i].append(ref)
            payload = encode(message.model_dump(mode="json")).encode(
                "utf-8", errors="surrogatepass"
            )
            self.indexed_bytes += len(payload)
            self.prefixes.append(
                fingerprint(
                    encode(
                        [
                            self.prefixes[-1],
                            hashlib.sha256(payload).hexdigest(),
                            self.by_message[i],
                            self.files.get(i),
                        ]
                    )
                )
            )

    def legacy_digest(self, messages: Sequence[BaseMessage]) -> str:
        digest = fingerprint(self.thread)
        for i, message in enumerate(messages):
            digest = fingerprint(
                encode(
                    [
                        digest,
                        message.id,
                        message.content,
                        self.by_message[i],
                        self.files.get(i),
                    ]
                )
            )
        return digest

    def _user(
        self,
        i: int,
        message: HumanMessage,
        layout: AttachmentContent | None,
        allowed: set[tuple[str, str]],
        latest: dict[tuple[str, str], str],
    ) -> None:
        if layout is None and isinstance(message.content, list):
            # Legacy blocks can mix user text and injected documents.
            prompt = message.additional_kwargs.get("display_content")
            if not isinstance(prompt, str) or not prompt:
                return
        else:
            prompt = layout.prompt if layout else extract_text_content(message.content)
        user = self._add(
            i,
            message,
            "user",
            prompt,
            encode(layout.refs) if layout else "",
        )
        if layout:
            for span in layout.spans:
                identity = span["file_id"], span["injection_mode"]
                latest.pop(identity, None)
                if identity not in allowed:
                    continue
                blocks = layout.payload(span)
                if identity[1] == "image":
                    # This is a file locator only, never a substitute for image bytes.
                    metadata = next(
                        r for r in layout.refs if r["file_id"] == identity[0]
                    )
                    locator = self._add(
                        i,
                        message,
                        "file",
                        encode(
                            {
                                **metadata,
                                "payload_sha256": fingerprint(encode(blocks)),
                                "image_available": False,
                            }
                        ),
                        metadata["original_filename"],
                        file_id=identity[0],
                        mode=identity[1],
                    )
                    if locator:
                        latest[identity] = locator
                    continue
                if (
                    len(blocks) != 1
                    or not isinstance(blocks[0], dict)
                    or not isinstance(blocks[0].get("text"), str)
                ):
                    continue
                name = next(
                    r["original_filename"]
                    for r in layout.refs
                    if r["file_id"] == identity[0]
                )
                ref = self._add(
                    i,
                    message,
                    "attachment",
                    blocks[0]["text"],
                    f"{identity[0]} {identity[1]} {name}",
                    file_id=identity[0],
                    mode=identity[1],
                )
                if ref:
                    latest[identity] = ref
            self.files[i] = {
                r["file_id"]: latest[key]
                for r in layout.refs
                if (key := (r["file_id"], r["injection_mode"])) in latest
            }
            if user:
                self.user_files[user] = self.files[i]

    def _add(
        self,
        i: int,
        message: BaseMessage,
        kind: str,
        text: str,
        label: str = "",
        *,
        file_id: str | None = None,
        resource_id: int | None = None,
        mode: str | None = None,
    ) -> str | None:
        # Never serialize runtime state, provider metadata, hidden reasoning or exceptions.
        if _SECRET.search(text) or _SECRET.search(label):
            return None
        version = fingerprint(text)
        text = self._texts.setdefault(version, text)
        key = fingerprint(
            encode([self.thread, message.id or i, kind, label, version, resource_id])
        )
        ref = f"{kind}_{key[:24]}"
        self.origins.setdefault(ref, i)
        self.sources[ref] = ContextSourceRef(
            ref, kind, version, label[:96], text, file_id, resource_id, mode
        )
        self.by_message[i].append(ref)
        return ref

    def _tool(self, i: int, message: ToolMessage) -> None:
        label = f"{message.name} {message.tool_call_id} {message.status}"
        if message.status == "error":
            return
        text = extract_text_content(message.content)
        if message.name == "query":
            self._add(i, message, "user", text, label)
        self._add(i, message, "result", text, label)
        data = message.artifact
        if data is None:
            return
        try:
            serialized = encode(data)
        except (TypeError, ValueError, RecursionError):
            return
        self._add(i, message, "artifact", serialized, label)
        if not isinstance(data, dict) or data.get("status") != "parsed":
            return
        detail = data.get("detail")
        rid = data.get("resource_id")
        if (
            not isinstance(detail, dict)
            or type(rid) is not int
            or detail.get("id") != rid
        ):
            return
        if message.name == "analyze_resume" and data.get("resource_type") == "resume":
            kind, field = "resume", "sections"
        elif (
            message.name == "analyze_job_description"
            and data.get("resource_type") == "job_description"
        ):
            kind, field = "jd", "result"
        else:
            return
        if field in detail and "raw_text" in detail:
            self._add(
                i,
                message,
                kind,
                encode({"raw_text": detail["raw_text"], field: detail[field]}),
                f"{kind} {rid} {data.get('job_id')}",
                resource_id=rid,
            )

    def refs(self, index: int) -> list[str]:
        return list(
            dict.fromkeys(
                [*self.by_message[index], *self.files.get(index, {}).values()]
            )
        )

    def resolve(self, ref: str) -> tuple[ContextSourceRef, str]:
        source = self.sources.get(ref)
        if source is None:
            raise LookupError("unknown_or_out_of_scope")
        if source.file_id or source.resource_id is not None:
            with self.database.session_scope() as session:
                if source.file_id:
                    association = ChatThreadFileRepository(session).get(
                        self.thread, source.file_id
                    )
                    if not association or association.injection_mode != source.mode:
                        raise LookupError("deleted_or_out_of_scope")
                elif source.resource_id is not None:
                    if source.kind == "resume":
                        row = ResumeExtractionRepository(session).get_by_resume_id(
                            source.resource_id
                        )
                        if not row:
                            raise LookupError("deleted")
                        value = {"raw_text": row.raw_text, "sections": row.sections}
                    else:
                        jd = JobDescriptionAnalysisRepository(session).get_by_id(
                            source.resource_id
                        )
                        if not jd:
                            raise LookupError("deleted")
                        value = {"raw_text": jd.raw_text, "result": jd.result}
                    if encode(value) != source.text:
                        return source, "checkpoint_artifact_record_changed"
                    return source, "repository"
        return source, "checkpoint"


__all__ = ["ContextSourceRef", "SourceRegistry", "RETRIEVAL_NAMES", "encode"]
