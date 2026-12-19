import json
from pathlib import Path
from typing import Any

from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    message_to_dict,
)

import tests.history_b.audit as audit_module
from schemas.query import QueryOption, QueryRequest
from utils.chat_attachment_content import (
    ATTACHMENT_LAYOUT_KEY,
    visible_attachment_prompt,
)


class _TokenEncoding:
    def encode_ordinary(self, text: str) -> list[int]:
        return list(range(len(text)))


def _write_messages(path: Path, messages: list[Any]) -> None:
    path.write_text(
        "\n".join(
            json.dumps(message_to_dict(message), ensure_ascii=False)
            for message in messages
        )
        + "\n",
        encoding="utf-8",
    )


def test_audit_validates_native_tools_query_jd_and_attachments(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(audit_module, "_local_o200k_encoding", _TokenEncoding)
    attachment_ref = {
        "file_id": "FILE01",
        "original_filename": "notes.txt",
        "media_type": "text/plain",
        "injection_mode": "text",
    }
    visible_text = visible_attachment_prompt(
        "请参考文件", ["- FILE01 (notes.txt, mode=text)"]
    )
    attached_user = HumanMessage(
        content=[
            {"type": "text", "text": visible_text},
            {"type": "text", "text": "附件内容：经历与技术项目。"},
        ],
        additional_kwargs={
            "display_content": "请参考文件",
            "attachments": [attachment_ref],
            ATTACHMENT_LAYOUT_KEY: {
                "version": 1,
                "spans": [
                    {
                        "file_id": "FILE01",
                        "injection_mode": "text",
                        "start": 1,
                        "end": 2,
                    }
                ],
            },
        },
    )
    request = QueryRequest(
        question="下一步做什么？",
        selection_mode="single",
        options=[
            QueryOption(id="revise", label="修改", description="先改简历"),
            QueryOption(id="apply", label="申请", description="现在投递"),
        ],
    )
    query_args = request.model_dump(exclude={"type"})
    jd_result = {"job_title": "后端工程师", "skills": ["Python"]}
    jd_artifact = {
        "resource_type": "job_description",
        "resource_id": 21,
        "job_id": "job-21",
        "status": "parsed",
        "detail": {"id": 21, "raw_text": "岗位职责：开发服务。", "result": jd_result},
    }
    messages = [
        attached_user,
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "query",
                    "args": query_args,
                    "id": "call-query",
                    "type": "tool_call",
                }
            ],
        ),
        ToolMessage(
            name="query",
            tool_call_id="call-query",
            content=json.dumps(
                {
                    "selected_options": [{"id": "revise", "label": "修改"}],
                    "free_text": None,
                    "note": "先检查重点经历",
                },
                ensure_ascii=False,
            ),
            artifact=query_args,
        ),
        AIMessage(content="我会先按你的选择检查简历。"),
        AIMessage(
            content="",
            tool_calls=[
                {
                    "name": "analyze_job_description",
                    "args": {"jd_text": "岗位职责：开发服务。", "file_ids": []},
                    "id": "call-jd",
                    "type": "tool_call",
                }
            ],
        ),
        ToolMessage(
            name="analyze_job_description",
            tool_call_id="call-jd",
            content=json.dumps(
                {
                    "resource_type": "job_description",
                    "resource_id": 21,
                    "job_id": "job-21",
                    "status": "parsed",
                    "result": jd_result,
                },
                ensure_ascii=False,
            ),
            artifact=jd_artifact,
        ),
        AIMessage(content="JD 已记录。"),
    ]
    history = tmp_path / "messages.jsonl"
    _write_messages(history, messages)

    report = audit_module.audit(history)

    assert report["valid"] is True
    assert report["message_count"] == len(messages)
    assert report["role_counts"] == {"ai": 4, "human": 1, "tool": 2}
    assert report["tool_calls_by_name"] == {
        "analyze_job_description": 1,
        "query": 1,
    }
    assert report["tool_results_by_name"] == report["tool_calls_by_name"]
    assert report["paired_tool_call_count"] == 2
    assert report["query_decision_count"] == 1
    assert report["jd_artifact_count"] == 1
    assert report["attachment_reference_count"] == 1
    assert report["attachment_layout_validated_messages"] == 1
    assert isinstance(report["o200k_tokens"], int)
    assert report["o200k_tokens"] > 0
    assert isinstance(report["estimated_tokens"], int)
    assert report["estimated_tokens"] > 0


def test_audit_reports_duplicate_content_and_tool_order_errors(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(audit_module, "_local_o200k_encoding", _TokenEncoding)
    messages = [
        HumanMessage(content="重复问题"),
        HumanMessage(content="重复问题"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "first", "args": {}, "id": "first-id", "type": "tool_call"},
                {"name": "second", "args": {}, "id": "second-id", "type": "tool_call"},
            ],
        ),
        ToolMessage(content="二", name="second", tool_call_id="second-id"),
        ToolMessage(content="一", name="first", tool_call_id="first-id"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "again", "args": {}, "id": "first-id", "type": "tool_call"}
            ],
        ),
    ]
    history = tmp_path / "messages.jsonl"
    _write_messages(history, messages)

    report = audit_module.audit(history)

    assert report["valid"] is False
    assert report["duplicate_content_groups"] == 1
    assert report["duplicate_content_messages"] == 1
    assert report["unique_content_count"] == 3
    assert report["unique_tool_call_ids"] == 2
    assert any("tool result order mismatch" in error for error in report["errors"])
    assert any("duplicate tool call ID" in error for error in report["errors"])
    assert any("has no matching result" in error for error in report["errors"])


def test_audit_returns_errors_for_invalid_jsonl_and_missing_file(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(audit_module, "_local_o200k_encoding", _TokenEncoding)
    history = tmp_path / "broken.jsonl"
    history.write_text('{"type":\n', encoding="utf-8")

    malformed = audit_module.audit(history)
    missing = audit_module.audit(tmp_path / "missing.jsonl")

    assert malformed["valid"] is False
    assert any("invalid JSON" in error for error in malformed["errors"])
    assert missing["valid"] is False
    assert any("cannot read UTF-8 JSONL" in error for error in missing["errors"])
