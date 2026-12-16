"""Offline structural audit for native LangChain history JSONL files."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    convert_to_openai_messages,
    message_to_dict,
    messages_from_dict,
)

from agent.compaction.token_counter import ApproximateTokenCounter
from schemas.chat_file import ChatAttachmentRef
from schemas.query import QueryAnswer, QueryRequest
from utils.chat_attachment_content import ATTACHMENT_LAYOUT_KEY, attachment_content

_O200K_URL = "https://openaipublic.blob.core.windows.net/encodings/o200k_base.tiktoken"
_O200K_SHA256 = "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d"
_O200K_CACHE_KEY = hashlib.sha1(_O200K_URL.encode()).hexdigest()
_QUERY_FIELDS = ("question", "selection_mode", "options")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _record_error(errors: list[str], line: int | None, message: str) -> None:
    errors.append(f"line {line}: {message}" if line is not None else message)


def _local_o200k_encoding() -> Any:
    """Load o200k_base only when its verified vocab is already cached locally."""
    if "TIKTOKEN_CACHE_DIR" in os.environ:
        cache_dir = os.environ["TIKTOKEN_CACHE_DIR"]
    elif "DATA_GYM_CACHE_DIR" in os.environ:
        cache_dir = os.environ["DATA_GYM_CACHE_DIR"]
    else:
        cache_dir = str(Path(tempfile.gettempdir()) / "data-gym-cache")
    if not cache_dir:
        raise FileNotFoundError("tiktoken cache is disabled")

    cache_path = Path(cache_dir) / _O200K_CACHE_KEY
    if not cache_path.is_file():
        raise FileNotFoundError("verified o200k_base vocab is not cached locally")
    if hashlib.sha256(cache_path.read_bytes()).hexdigest() != _O200K_SHA256:
        raise ValueError("cached o200k_base vocab failed its SHA-256 check")

    import tiktoken

    return tiktoken.get_encoding("o200k_base")


def _content_fingerprint(content: Any) -> str | None:
    if content is None or content == "" or content == []:
        return None
    return hashlib.sha256(
        _canonical(content).encode("utf-8", errors="surrogatepass")
    ).hexdigest()


def _wire_o200k_tokens(messages: list[BaseMessage], encoding: Any) -> int:
    # Match the cut exporter: count wire values with a per-message allowance.
    total = 3
    for message in messages:
        wire = convert_to_openai_messages([message])[0]
        total += 3
        for value in wire.values():
            if value is not None:
                text = (
                    value
                    if isinstance(value, str)
                    else json.dumps(value, ensure_ascii=False, separators=(",", ":"))
                )
                total += len(encoding.encode_ordinary(text))
    return total


def _approximate_tokens(messages: list[BaseMessage]) -> int:
    async def count() -> int:
        return await ApproximateTokenCounter().acount(
            system_prompts=[], messages=messages, tools=[]
        )

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(count())
    # The public audit remains synchronous when called by an async client.
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(lambda: asyncio.run(count())).result()


def _validate_query(
    message: ToolMessage,
    call_args: dict[str, Any] | None,
    line: int,
    errors: list[str],
) -> None:
    artifact = message.artifact
    if not isinstance(artifact, dict):
        _record_error(errors, line, "query tool result is missing its request artifact")
        return

    try:
        request = QueryRequest.model_validate(artifact)
    except Exception as error:
        _record_error(errors, line, f"invalid query request artifact: {error}")
        return

    if call_args is not None:
        args = {key: call_args[key] for key in _QUERY_FIELDS if key in call_args}
        if _canonical(args) != _canonical(request.model_dump(exclude={"type"})):
            _record_error(errors, line, "query artifact does not match its tool call")

    if not isinstance(message.content, str):
        _record_error(errors, line, "query tool result content is not JSON text")
        return
    try:
        answer_data = json.loads(message.content)
    except json.JSONDecodeError as error:
        _record_error(errors, line, f"query tool result is not valid JSON: {error}")
        return
    if not isinstance(answer_data, dict):
        _record_error(errors, line, "query tool result JSON is not an object")
        return

    selected = answer_data.get("selected_options")
    if not isinstance(selected, list):
        _record_error(errors, line, "query result is missing selected_options")
        return
    selected_ids: list[str] = []
    available = {option.id: option.label for option in request.options}
    for option in selected:
        if not isinstance(option, dict) or not isinstance(option.get("id"), str):
            _record_error(
                errors, line, "query result contains a malformed selected option"
            )
            continue
        option_id = option["id"]
        selected_ids.append(option_id)
        if option_id not in available:
            _record_error(
                errors, line, f"query selected unknown option ID {option_id!r}"
            )
        elif option.get("label") != available[option_id]:
            _record_error(
                errors, line, f"query label does not match option ID {option_id!r}"
            )

    try:
        answer = QueryAnswer(
            selected_option_ids=selected_ids,
            free_text=answer_data.get("free_text"),
            note=answer_data.get("note"),
        )
        normalized = answer.for_request(request)
        if normalized.selected_option_ids != selected_ids:
            _record_error(errors, line, "query selections are not in request order")
    except Exception as error:
        _record_error(errors, line, f"invalid query decision: {error}")


def _validate_jd_artifact(message: ToolMessage, line: int, errors: list[str]) -> None:
    artifact = message.artifact
    if not isinstance(artifact, dict):
        _record_error(errors, line, "JD tool result is missing its persisted artifact")
        return

    if artifact.get("resource_type") != "job_description":
        _record_error(errors, line, "JD artifact has an invalid resource_type")
    resource_id = artifact.get("resource_id")
    if type(resource_id) is not int or resource_id <= 0:
        _record_error(errors, line, "JD artifact has an invalid resource_id")
    if not isinstance(artifact.get("job_id"), str) or not artifact["job_id"].strip():
        _record_error(errors, line, "JD artifact has an invalid job_id")

    status = artifact.get("status")
    if status not in ("parsed", "failed", "processing"):
        _record_error(errors, line, "JD artifact has an invalid status")
    if status == "parsed":
        detail = artifact.get("detail")
        if not isinstance(detail, dict):
            _record_error(errors, line, "parsed JD artifact is missing detail")
            return
        if detail.get("id") != resource_id:
            _record_error(errors, line, "JD detail ID does not match resource_id")
        if (
            not isinstance(detail.get("raw_text"), str)
            or not detail["raw_text"].strip()
        ):
            _record_error(errors, line, "parsed JD artifact is missing its raw_text")
        if not isinstance(detail.get("result"), dict):
            _record_error(
                errors, line, "parsed JD artifact is missing its structured result"
            )
        if not isinstance(message.content, str):
            _record_error(errors, line, "JD tool result content is not JSON text")
            return
        try:
            result_content = json.loads(message.content)
        except json.JSONDecodeError as error:
            _record_error(errors, line, f"JD result summary is not valid JSON: {error}")
            return
        if not isinstance(result_content, dict):
            _record_error(errors, line, "JD result summary JSON is not an object")
            return
        for key in ("resource_type", "resource_id", "job_id", "status"):
            if result_content.get(key) != artifact.get(key):
                _record_error(
                    errors,
                    line,
                    f"JD result summary does not match artifact field {key}",
                )
        if result_content.get("result") != detail.get("result"):
            _record_error(
                errors, line, "JD result summary does not preserve the artifact result"
            )


def _validate_attachments(
    message: BaseMessage,
    line: int,
    errors: list[str],
    file_metadata: dict[str, tuple[str, str | None]],
) -> tuple[int, bool]:
    additional_kwargs = message.additional_kwargs
    if (
        not isinstance(additional_kwargs, dict)
        or "attachments" not in additional_kwargs
    ):
        return 0, False
    if not isinstance(message, HumanMessage):
        _record_error(
            errors, line, "attachment references are only valid on human messages"
        )
        return 0, False

    raw_refs = additional_kwargs["attachments"]
    if not isinstance(raw_refs, list):
        _record_error(errors, line, "attachments metadata is not a list")
        return 0, False

    valid_refs: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, raw_ref in enumerate(raw_refs):
        try:
            ref = ChatAttachmentRef.model_validate(raw_ref)
        except Exception as error:
            _record_error(
                errors, line, f"invalid attachment reference {index}: {error}"
            )
            continue
        if not ref.file_id.strip() or not ref.original_filename.strip():
            _record_error(
                errors, line, "attachment file_id and filename must be non-empty"
            )
        if ref.injection_mode not in {"text", "ocr_text", "image"}:
            _record_error(
                errors, line, f"unsupported attachment mode {ref.injection_mode!r}"
            )
        if ref.file_id in seen:
            _record_error(
                errors,
                line,
                f"duplicate attachment file_id {ref.file_id!r} in one message",
            )
        seen.add(ref.file_id)
        metadata = (ref.original_filename, ref.media_type)
        previous = file_metadata.setdefault(ref.file_id, metadata)
        if previous != metadata:
            _record_error(
                errors, line, f"attachment metadata changed for file_id {ref.file_id!r}"
            )
        valid_refs.append(ref.model_dump(mode="json"))

    has_layout = ATTACHMENT_LAYOUT_KEY in additional_kwargs
    if has_layout:
        if not valid_refs or attachment_content(message) is None:
            _record_error(
                errors,
                line,
                "attachment content does not match its references and layout",
            )
    else:
        # Older histories can carry references without the server-written span layout.
        display_content = additional_kwargs.get("display_content")
        if display_content is not None and not isinstance(display_content, str):
            _record_error(errors, line, "legacy attachment display_content is not text")
    return len(valid_refs), has_layout and bool(valid_refs) and attachment_content(
        message
    ) is not None


def audit(path: Path) -> dict[str, Any]:
    """Audit a JSONL file of ``message_to_dict`` records without network or DB access."""
    path = Path(path)
    errors: list[str] = []
    result: dict[str, Any] = {
        "path": str(path),
        "valid": False,
        "message_count": 0,
        "role_counts": {},
        "tool_call_count": 0,
        "tool_result_count": 0,
        "paired_tool_call_count": 0,
        "tool_calls_by_name": {},
        "tool_results_by_name": {},
        "unique_tool_call_ids": 0,
        "unique_message_ids": 0,
        "attachment_reference_count": 0,
        "unique_attachment_ids": 0,
        "attachment_messages": 0,
        "attachment_layout_validated_messages": 0,
        "query_decision_count": 0,
        "jd_artifact_count": 0,
        "nonempty_content_count": 0,
        "unique_content_count": 0,
        "duplicate_content_groups": 0,
        "duplicate_content_messages": 0,
        "duplicate_content_ratio": 0.0,
        "o200k_tokens": None,
        "o200k_tokens_scope": "OpenAI wire values plus 3 tokens per message and 3 for framing; excludes system prompts and tool schemas",
        "estimated_tokens": None,
        "estimated_tokens_scope": "history messages only; excludes system prompts and tool schemas",
        "errors": errors,
    }

    try:
        raw_text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as error:
        _record_error(errors, None, f"cannot read UTF-8 JSONL: {error}")
        return result

    role_counts: Counter[str] = Counter()
    calls_by_name: Counter[str] = Counter()
    results_by_name: Counter[str] = Counter()
    content_counts: Counter[str] = Counter()
    file_metadata: dict[str, tuple[str, str | None]] = {}
    messages: list[BaseMessage] = []
    all_call_ids: set[str] = set()
    message_ids: set[str] = set()
    responded_call_ids: set[str] = set()
    call_names: dict[str, str] = {}
    call_args: dict[str, dict[str, Any] | None] = {}
    pending: list[str] = []

    for line_number, raw_line in enumerate(raw_text.splitlines(), start=1):
        if not raw_line.strip():
            _record_error(
                errors, line_number, "blank lines are not valid JSONL records"
            )
            continue
        try:
            record = json.loads(raw_line)
        except json.JSONDecodeError as error:
            _record_error(errors, line_number, f"invalid JSON: {error.msg}")
            continue
        if not isinstance(record, dict) or not isinstance(record.get("data"), dict):
            _record_error(
                errors, line_number, "record must have LangChain type and data fields"
            )
            continue
        if not isinstance(record.get("type"), str):
            _record_error(errors, line_number, "record type must be a string")
            continue
        if record["data"].get("type", record["type"]) != record["type"]:
            _record_error(
                errors, line_number, "outer and inner LangChain message types differ"
            )
            continue
        try:
            message = messages_from_dict([record])[0]
        except Exception as error:
            _record_error(
                errors,
                line_number,
                f"LangChain message deserialization failed: {error}",
            )
            continue

        try:
            if _canonical(message_to_dict(message)) != _canonical(record):
                _record_error(
                    errors,
                    line_number,
                    "LangChain message round-trip changed its serialized data",
                )
        except Exception as error:
            _record_error(
                errors, line_number, f"LangChain message serialization failed: {error}"
            )

        messages.append(message)
        role_counts[message.type] += 1
        if message.id:
            if message.id in message_ids:
                _record_error(
                    errors, line_number, f"duplicate message ID {message.id!r}"
                )
            message_ids.add(message.id)
        if pending and not isinstance(message, ToolMessage):
            _record_error(
                errors, line_number, "non-tool message interrupts pending tool results"
            )
        fingerprint = _content_fingerprint(message.content)
        if fingerprint is not None:
            content_counts[fingerprint] += 1

        attachment_count, layout_valid = _validate_attachments(
            message, line_number, errors, file_metadata
        )
        result["attachment_reference_count"] += attachment_count
        if attachment_count:
            result["attachment_messages"] += 1
        if layout_valid:
            result["attachment_layout_validated_messages"] += 1

        if isinstance(message, AIMessage):
            if message.invalid_tool_calls:
                _record_error(
                    errors, line_number, "AI message contains invalid tool calls"
                )
            for tool_call in message.tool_calls:
                call_id = tool_call.get("id")
                name = tool_call.get("name")
                args = tool_call.get("args")
                if not isinstance(call_id, str) or not call_id.strip():
                    _record_error(
                        errors, line_number, "AI tool call is missing a non-empty ID"
                    )
                    continue
                if call_id in all_call_ids:
                    _record_error(
                        errors, line_number, f"duplicate tool call ID {call_id!r}"
                    )
                else:
                    all_call_ids.add(call_id)
                normalized_name = (
                    name if isinstance(name, str) and name else "<unknown>"
                )
                pending.append(call_id)
                call_names[call_id] = normalized_name
                call_args[call_id] = args if isinstance(args, dict) else None
                calls_by_name[normalized_name] += 1

        elif isinstance(message, ToolMessage):
            call_id = message.tool_call_id
            name = message.name or call_names.get(call_id, "<unknown>")
            results_by_name[name] += 1
            if call_id in responded_call_ids:
                _record_error(
                    errors, line_number, f"duplicate tool result ID {call_id!r}"
                )
            elif call_id not in all_call_ids:
                _record_error(
                    errors,
                    line_number,
                    f"tool result has no preceding call ID {call_id!r}",
                )
            else:
                responded_call_ids.add(call_id)
                if not pending:
                    _record_error(
                        errors,
                        line_number,
                        f"tool result ID {call_id!r} is out of sequence",
                    )
                elif pending[0] != call_id:
                    _record_error(
                        errors,
                        line_number,
                        f"tool result order mismatch: expected {pending[0]!r}, got {call_id!r}",
                    )
                    if call_id in pending:
                        pending.remove(call_id)
                else:
                    pending.pop(0)
                expected_name = call_names.get(call_id)
                if name != "<unknown>" and expected_name and name != expected_name:
                    _record_error(
                        errors,
                        line_number,
                        f"tool result name {name!r} does not match call {expected_name!r}",
                    )

            if name == "query":
                result["query_decision_count"] += 1
                _validate_query(message, call_args.get(call_id), line_number, errors)
            elif name == "analyze_job_description":
                result["jd_artifact_count"] += 1
                _validate_jd_artifact(message, line_number, errors)

    for call_id in pending:
        _record_error(errors, None, f"tool call ID {call_id!r} has no matching result")

    result["message_count"] = len(messages)
    result["role_counts"] = dict(sorted(role_counts.items()))
    result["tool_call_count"] = sum(calls_by_name.values())
    result["tool_result_count"] = sum(results_by_name.values())
    result["paired_tool_call_count"] = len(responded_call_ids)
    result["tool_calls_by_name"] = dict(sorted(calls_by_name.items()))
    result["tool_results_by_name"] = dict(sorted(results_by_name.items()))
    result["unique_tool_call_ids"] = len(all_call_ids)
    result["unique_message_ids"] = len(message_ids)
    result["unique_attachment_ids"] = len(file_metadata)
    result["nonempty_content_count"] = sum(content_counts.values())
    result["unique_content_count"] = len(content_counts)
    result["duplicate_content_groups"] = sum(
        count > 1 for count in content_counts.values()
    )
    result["duplicate_content_messages"] = sum(
        count - 1 for count in content_counts.values()
    )
    if content_counts:
        result["duplicate_content_ratio"] = round(
            result["duplicate_content_messages"] / result["nonempty_content_count"], 6
        )

    if not messages:
        _record_error(errors, None, "history contains no valid LangChain messages")
    try:
        encoding = _local_o200k_encoding()
        result["o200k_tokens"] = _wire_o200k_tokens(messages, encoding)
    except Exception as error:
        _record_error(
            errors, None, f"o200k_base local tokenization unavailable: {error}"
        )
    try:
        result["estimated_tokens"] = _approximate_tokens(messages)
    except Exception as error:
        _record_error(errors, None, f"ApproximateTokenCounter failed: {error}")

    result["valid"] = not errors
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path, help="messages.jsonl to audit")
    args = parser.parse_args()
    report = audit(args.path)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["audit"]
