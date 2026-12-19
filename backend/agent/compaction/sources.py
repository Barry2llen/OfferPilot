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


def is_input(m: BaseMessage) -> bool:
    """Stable one-based slots, allocated before visibility or importance filtering."""
    return isinstance(m, HumanMessage) or (
        isinstance(m, ToolMessage) and m.name == "query" and m.status == "success"
    )


def sensitive(text: str) -> bool:
    return bool(_SECRET.search(text))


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
    index: int | None = None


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


def _native_call(block: object) -> bool:
    if isinstance(block, dict) and block.get("type") == "non_standard":
        block = block.get("value")
    return isinstance(block, dict) and block.get("type") in (
        "function_call",
        "custom_tool_call",
        "tool_call",
        "tool_use",
    )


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
        # Link projections, result/artifact aliases and historical read pages
        # without changing the opaque IDs of previously saved evidence.
        self.resources: dict[int, tuple[str, int]] = {}
        self.deleted: frozenset[int] | None = None
        self._pending_calls: dict[str, tuple[int, str | None]] = {}
        self._call_results: dict[str, int] = {}
        self._analysis_calls: dict[int, tuple[int, str]] = {}
        self._hidden_calls: dict[int, set[str]] = {}
        self.input_count = 0
        self.user_refs: dict[int, str] = {}
        self.origins: dict[str, int] = {}
        self.sources: dict[str, ContextSourceRef] = {}
        self.by_message: dict[int, list[str]] = defaultdict(list)
        self.files: dict[int, dict[str, str]] = {}
        # Queued uploads may already have grants, but only checkpoint references
        # are dependencies of this request, including refs without payload spans.
        self._required_grants: set[tuple[str, str]] = set()
        self.missing_file_grant = False
        self.prefixes = [fingerprint(thread)]
        self.latest: dict[tuple[str, str], str] = {}
        self.keys: list[object] = []
        self.images: dict[str, tuple[dict, ...]] = {}
        self.indexed_bytes = 0
        self._extend(messages)

    def authorization(self) -> set[tuple[str, str]]:
        with self.database.session_scope() as session:
            return {
                (row.file_id, row.injection_mode)
                for row in ChatThreadFileRepository(session).list_by_thread(self.thread)
            }

    def file_grants_current(self) -> bool:
        return not self.missing_file_grant and (
            not self._required_grants or self._required_grants <= self.authorization()
        )

    def deleted_indexes(self) -> frozenset[int]:
        return self._missing(self.resources)

    def _missing(self, resources: dict[int, tuple[str, int]]) -> frozenset[int]:
        if not resources:
            return frozenset()
        with self.database.session_scope() as session:
            resumes = ResumeExtractionRepository(session).existing_ids(
                {rid for kind, rid in resources.values() if kind == "resume"}
            )
            jobs = JobDescriptionAnalysisRepository(session).existing_ids(
                {rid for kind, rid in resources.values() if kind == "jd"}
            )
        return frozenset(
            i
            for i, (kind, rid) in resources.items()
            if rid not in (resumes if kind == "resume" else jobs)
        )

    def resource_index(self, ref: str) -> int:
        # A single assistant message can issue both deleted and live analyses.
        return self._call_results.get(ref, self.origins[ref])

    def for_request(self) -> SourceRegistry:
        # This short-lived projection must never replace the cache entry.
        view = copy(self)
        view.deleted = self.deleted_indexes()
        if view.deleted:
            view.sources = {
                r: s
                for r, s in self.sources.items()
                if self.resource_index(r) not in view.deleted
            }
            view._hidden_calls = {}
            for index in view.deleted:
                if call := self._analysis_calls.get(index):
                    position, call_id = call
                    view._hidden_calls.setdefault(position, set()).add(call_id)
        return view

    def request_message(self, index: int, message: BaseMessage) -> BaseMessage:
        """Withhold deleted data only in the prepared request, keeping protocol pairs."""
        if not self.deleted:
            return message
        if isinstance(message, ToolMessage) and index in self.deleted:
            return ToolMessage(
                id=message.id,
                tool_call_id=message.tool_call_id,
                name=message.name,
                status="error",
                content='{"error":"deleted"}',
            )
        hidden = self._hidden_calls.get(index)
        if isinstance(message, AIMessage) and hidden:
            # Native call blocks and fallback metadata may replay the original arguments.
            content = message.content
            if isinstance(content, list):
                content = [block for block in content if not _native_call(block)]
            kwargs = {
                k: v
                for k, v in message.additional_kwargs.items()
                if k not in {"tool_calls", "function_call", "tool_outputs"}
            }
            return message.model_copy(
                update={
                    "content": content,
                    "additional_kwargs": kwargs,
                    "tool_calls": [
                        {**call, "args": {}} if call.get("id") in hidden else call
                        for call in message.tool_calls
                    ],
                }
            )
        return message

    def references_available(self, refs: set[str]) -> bool:
        if not refs <= self.sources.keys():
            return False
        return not self._missing(
            {
                i: self.resources[i]
                for ref in refs
                if (i := self.resource_index(ref)) in self.resources
            }
        )

    def matches(self, messages: Sequence[BaseMessage]) -> bool:
        return len(messages) >= len(self.keys) and all(
            key == _signature(messages[i]) for i, key in enumerate(self.keys)
        )

    def still_current(self, messages: Sequence[BaseMessage]) -> bool:
        """Recheck candidate inputs after generation, including live file grants."""
        return (
            len(messages) == len(self.keys)
            and self.matches(messages)
            and self.file_grants_current()
        )

    def appended(self, messages: Sequence[BaseMessage]) -> SourceRegistry | None:
        if self.missing_file_grant or not self.matches(messages):
            return None
        tail = messages[len(self.keys) :]
        allowed = self.authorization() if self._required_grants else None
        if allowed is not None and not self._required_grants <= allowed:
            return None
        if not tail:
            return self
        # Published indexes remain stable for in-flight tools. Only new buckets mutate.
        result = copy(self)
        result._required_grants = self._required_grants.copy()
        result._texts = self._texts.copy()
        result.origins = self.origins.copy()
        result.user_refs = self.user_refs.copy()
        result.resources = self.resources.copy()
        result._pending_calls = self._pending_calls.copy()
        result._call_results = self._call_results.copy()
        result._analysis_calls = self._analysis_calls.copy()
        result.sources = self.sources.copy()
        result.by_message = self.by_message.copy()
        result.files = self.files.copy()
        result.latest = self.latest.copy()
        result.prefixes = self.prefixes.copy()
        result.keys = self.keys.copy()
        result.images = self.images.copy()
        result._extend(tail, allowed)
        return result

    def _extend(
        self,
        messages: Sequence[BaseMessage],
        allowed: set[tuple[str, str]] | None = None,
    ) -> None:
        for i, message in enumerate(messages, len(self.keys)):
            self.keys.append(_signature(message))
            if is_input(message):
                self.input_count += 1
            if not isinstance(message, ToolMessage):
                self._pending_calls.clear()
            layout = (
                attachment_content(message)
                if isinstance(message, HumanMessage)
                else None
            )
            if isinstance(message, HumanMessage):
                if layout and allowed is None:
                    allowed = self.authorization()
                self._user(i, message, layout, allowed, self.latest)
            elif isinstance(message, AIMessage):
                if text := extract_text_content(message.content):
                    self._add(i, message, "assistant", text)
                for call in message.tool_calls:
                    if call["name"] not in RETRIEVAL_NAMES:
                        call_ref = self._add(
                            i, message, "call", encode(call), call["name"]
                        )
                        if call_id := call.get("id"):
                            self._pending_calls[call_id] = (i, call_ref)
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
                    if binding := self.resources.get(self.resource_index(ref)):
                        self.resources[i] = binding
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

    def _user(
        self,
        i: int,
        message: HumanMessage,
        layout: AttachmentContent | None,
        allowed: set[tuple[str, str]] | None,
        latest: dict[tuple[str, str], str],
    ) -> None:
        if (
            layout is None
            and message.additional_kwargs.get("attachments")
            and isinstance(message.content, list)
        ):
            # Without a trusted span boundary, old injected data has no safe raw fallback.
            self.missing_file_grant = True
        if layout is None and isinstance(message.content, list):
            # Legacy blocks can mix user text and injected documents.
            prompt = message.additional_kwargs.get("display_content")
            if not isinstance(prompt, str) or not prompt:
                return
        else:
            prompt = layout.prompt if layout else extract_text_content(message.content)
        self._add(
            i,
            message,
            "user",
            prompt,
            encode(layout.refs) if layout else "",
        )
        if layout:
            assert allowed is not None
            required = {(r["file_id"], r["injection_mode"]) for r in layout.refs}
            self._required_grants.update(required)
            if not required <= allowed:
                self.missing_file_grant = True
            for span in layout.spans:
                identity = span["file_id"], span["injection_mode"]
                latest.pop(identity, None)
                if identity not in allowed:
                    # Without a handle the attachment layer would retain the raw blocks.
                    self.missing_file_grant = True
                    continue
                blocks = layout.payload(span)
                if identity[1] == "image":
                    # Keep bytes in the existing raw history, never in retrieval responses.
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
                                "image_pages": len(blocks),
                            }
                        ),
                        metadata["original_filename"],
                        file_id=identity[0],
                        mode=identity[1],
                    )
                    if locator:
                        latest[identity] = locator
                        self.images[locator] = tuple(
                            b for b in blocks if isinstance(b, dict)
                        )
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
        if sensitive(text) or sensitive(label):
            return None
        version = fingerprint(text)
        text = self._texts.setdefault(version, text)
        key = fingerprint(
            encode([self.thread, message.id or i, kind, label, version, resource_id])
        )
        ref = f"{kind}_{key[:24]}"
        self.origins.setdefault(ref, i)
        index = self.input_count if kind == "user" else None
        if index is not None:
            self.user_refs[index] = ref
        self.sources[ref] = ContextSourceRef(
            ref, kind, version, label[:96], text, file_id, resource_id, mode, index
        )
        self.by_message[i].append(ref)
        return ref

    def _tool(self, i: int, message: ToolMessage) -> None:
        label = f"{message.name} {message.tool_call_id} {message.status}"
        if message.status == "error":
            return
        text = extract_text_content(message.content)
        if is_input(message):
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
        self.resources[i] = (kind, rid)
        if call := self._pending_calls.pop(message.tool_call_id, None):
            position, call_ref = call
            self._analysis_calls[i] = (position, message.tool_call_id)
            if call_ref:
                self._call_results[call_ref] = i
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
        if self.deleted and index in self.deleted:
            return []
        return list(
            dict.fromkeys(
                ref
                for ref in (
                    *self.by_message[index],
                    *self.files.get(index, {}).values(),
                )
                if ref in self.sources
            )
        )

    def resolve(self, ref: str) -> tuple[ContextSourceRef, str]:
        source = self.sources.get(ref)
        if source is None:
            raise LookupError("unknown_or_out_of_scope")
        if (
            source.resource_id is None
            and self.resource_index(ref) in self.resources
            and not self.references_available({ref})
        ):
            raise LookupError("deleted")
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


__all__ = [
    "ContextSourceRef",
    "SourceRegistry",
    "RETRIEVAL_NAMES",
    "encode",
    "is_input",
    "sensitive",
]
