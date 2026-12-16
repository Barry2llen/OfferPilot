"""Audit window exports against their native history and source records offline."""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import re
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
    messages_from_dict,
)

from agent.compaction.retrieval import context_tools
from agent.compaction.sources import SourceRegistry, fingerprint
from agent.compaction.summary_xml import query_history
from db.engine import DatabaseManager
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from schemas.config import SQLiteDatabaseConfig
from tests.history_b.audit import audit
from tests.history_b.generate import verify_recovery
from utils.chat_attachment_content import attachment_content

TARGETS = (64000, 128000, 256000, 512000, 900000, 1000000)
DEFAULT_ROOT = Path("dev/history-b/windows")


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _write(path: Path, value: Any) -> None:
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _source_path(root: Path, name: str) -> Path:
    local = root / name
    return local if local.exists() else root.parent / name


def _records(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def _folder_name(cut: dict[str, Any]) -> str:
    name = cut.get("folder", f"{cut['target'] // 1000}k")
    if not isinstance(name, str) or Path(name).name != name or name in (".", ".."):
        raise ValueError("Invalid window folder")
    return name


def _check_budget(cut: dict[str, Any]) -> None:
    fields = ("trigger", "budget", "main_estimate", "summary_estimate", "summary_limit")
    if all(cut.get(field) is not None for field in fields):
        if any(type(cut[field]) is not int or cut[field] <= 0 for field in fields):
            raise ValueError("Budget estimates must be positive integers")
        if not cut["trigger"] <= cut["main_estimate"] <= cut["budget"]:
            raise ValueError("Main estimate is outside the compaction budget")
        if cut["summary_estimate"] + cut["summary_limit"] + 10000 > cut["target"]:
            raise ValueError("Summary estimate exceeds the target budget")
    if cut.get("input_cap") is not None and cut.get("summary_estimate") is not None:
        if cut["summary_estimate"] + 10000 > cut["input_cap"]:
            raise ValueError("Summary estimate exceeds the input cap")


def _check_prefix(
    records: list[dict[str, Any]],
    source: list[dict[str, Any]],
    cut: dict[str, Any],
    manifest: dict[str, Any],
) -> list[BaseMessage]:
    turn = cut["turn"]
    if type(turn) is not int or not 1 <= turn <= len(manifest["turns"]):
        raise ValueError("Cut turn is outside the source manifest")
    step = manifest["turns"][turn - 1]
    if len(records) != cut["messages"] or len(records) != step["message_count"]:
        raise ValueError("Cut message count does not match the source checkpoint")
    if records != source[: len(records)]:
        raise ValueError(
            "Window is not the exact source prefix; possible timeline leak"
        )
    messages = messages_from_dict(records)
    if not messages or not isinstance(messages[0], HumanMessage):
        raise ValueError("Window must start with a human turn")
    if not isinstance(messages[-1], AIMessage) or messages[-1].tool_calls:
        raise ValueError("Window ends inside a turn")
    if sum(isinstance(m, HumanMessage) for m in messages) != turn:
        raise ValueError("Human turn count does not match the cut")
    return messages


def _check_task(
    task: dict[str, Any],
    expected: dict[str, Any],
    timeline: list[dict[str, Any]],
    oracle: list[dict[str, Any]],
    messages: list[BaseMessage],
    turn: int,
) -> dict[str, Any]:
    question = task.get("user")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("Task has no user prompt")
    if any(isinstance(m, HumanMessage) and m.content == question for m in messages):
        raise ValueError("Task prompt is already present in the history")
    facts = dict(oracle[turn - 1]["facts"])
    if not facts.get("decisions"):
        facts["primary_track"] = None
        facts["secondary_track"] = None
    if facts.get("timeline_stage") == "从暂停状态恢复":
        facts["job_search_status"] = "已恢复准备，实际投递是否恢复待确认"
    # Older synthetic oracle snapshots used "active" for both applications and
    # resumed preparation. Cross-check explicit events before trusting that label.
    if "job_search_status" in facts:
        if any(
            "我回来了" in t["user"] and "暂停投递" in t["user"] for t in timeline[:turn]
        ):
            facts["job_search_status"] = "已恢复准备，实际投递是否恢复待确认"
        elif facts["job_search_status"] == "active":
            facts["job_search_status"] = "已开始投递，具体进度待确认"
    if facts.get("resume_version") == "v1" and "resume_claim_status" in facts:
        facts.update(
            resume_claim_status="unverified_claim",
            payment_callback_guarantee="简历初稿声称 exactly-once，缺少实现与验证证据",
        )
    if facts.get("resume_version") == "v2":
        facts["order_create_idempotency"] = "用户称实现了创建请求幂等，本地测试证据待核"
    facts.pop("dialogue_source", None)
    if expected.get("state") != facts:
        raise ValueError("Expected state differs from the source oracle at the cut")

    decisions = []
    jobs = []
    resumes: list[dict[str, str]] = []
    for message in messages:
        if isinstance(message, HumanMessage):
            layout = attachment_content(message)
            if layout:
                names = {
                    ref["file_id"]: ref["original_filename"] for ref in layout.refs
                }
                for span in layout.spans:
                    if "求职简历" not in names.get(span["file_id"], ""):
                        continue
                    blocks = layout.payload(span)
                    text = "".join(
                        str(block.get("text", "")) if isinstance(block, dict) else block
                        for block in blocks
                    )
                    version = re.search(r"版本\s*(v\d+)", text)
                    if not version:
                        raise ValueError("Resume attachment has no explicit version")
                    resumes.append(
                        {
                            "file_id": span["file_id"],
                            "version": version.group(1),
                            "text": text,
                        }
                    )
        if not isinstance(message, ToolMessage):
            continue
        if message.name == "query" and isinstance(message.artifact, dict):
            answer = json.loads(str(message.content))
            decisions.append((message.artifact, answer))
        if message.name == "analyze_job_description" and isinstance(
            message.artifact, dict
        ):
            detail = message.artifact.get("detail")
            if isinstance(detail, dict):
                jobs.append(detail)
    matched = [
        (request, answer)
        for request, answer in decisions
        if isinstance(request.get("question"), str) and request["question"] in question
    ]
    if len(matched) != 1:
        raise ValueError("Task must identify one recorded query decision")
    request, answer = matched[0]
    labels = [item.get("label") for item in answer.get("selected_options", [])]
    if labels != [expected.get("choice")] or answer.get("note") != expected.get("note"):
        raise ValueError("Expected choice or note differs from the native query result")

    job = expected.get("job")
    if not isinstance(job, dict) or not isinstance(job.get("code"), str):
        raise ValueError("Expected job has no code")
    code = job["code"]
    if re.findall(r"GR-\d+", question) != [code]:
        raise ValueError("Task must request exactly the expected JD")
    matching = [
        item
        for item in timeline[:turn]
        if item.get("jd_meta") == job and isinstance(item.get("jd"), str)
    ]
    if len(matching) != 1:
        raise ValueError("Expected JD is absent or ambiguous before the cut")
    raw = matching[0]["jd"]
    native = [detail for detail in jobs if detail.get("raw_text") == raw]
    if len(native) != 1:
        raise ValueError("Expected JD has no unique native analysis artifact")
    result = native[0].get("result")
    if not isinstance(result, dict):
        raise ValueError("Expected JD has no structured result")
    salary = result.get("salary") or {}
    if (
        result.get("company_name") != job.get("company")
        or result.get("job_title") != job.get("role")
        or result.get("primary_location") != job.get("city")
        or salary.get("min_monthly") != job.get("base")
        or salary.get("max_monthly") != expected.get("salary_max_k")
        or expected.get("salary_max_k") != job.get("base", 0) + 5
        or salary.get("currency") != "CNY"
    ):
        raise ValueError("Expected JD fields differ from the native structured result")
    if not all(str(job.get(key, "")) in raw for key in ("company", "city", "code")):
        raise ValueError("Expected JD facts are missing from the original text")
    salary_match = re.search(
        r"(\d+(?:\.\d+)?)\s*[-–—~至到]\s*(\d+(?:\.\d+)?)\s*[kK]", raw
    )
    remote_match = re.search(r"远程(?:办公)?\s*(?:最多|上限)?\s*(\d+)\s*天", raw)
    if (
        not salary_match
        or float(salary_match[1]) != job["base"]
        or float(salary_match[2]) != expected["salary_max_k"]
        or not remote_match
        or int(remote_match[1]) != job.get("days")
    ):
        raise ValueError("Expected salary or remote days differ from the original JD")
    if not resumes:
        raise ValueError("No resume attachment exists before the cut")
    latest_resume = resumes[-1]
    if latest_resume["version"] != facts.get("resume_version"):
        raise ValueError("Expected resume version differs from the latest attachment")
    if latest_resume["version"] == "v1" and "exactly-once" not in latest_resume["text"]:
        raise ValueError("The v1 resume does not contain the recorded payment claim")
    if latest_resume["version"] in ("v2", "v3") and "mock" not in latest_resume["text"]:
        raise ValueError(
            "The updated resume does not record the mock callback boundary"
        )
    if latest_resume["version"] == "v3" and not all(
        term in latest_resume["text"] for term in ("本地", "三次", "一条订单")
    ):
        raise ValueError("The v3 resume lacks the local idempotency test evidence")
    return {
        "query_question": request["question"],
        "choice": labels[0],
        "note": answer.get("note"),
        "jd_code": code,
        "resume_file_ids": [r["file_id"] for r in resumes],
        "resume_version": latest_resume["version"],
    }


def _check_registry(
    registry: SourceRegistry, database: DatabaseManager
) -> dict[str, Any]:
    if registry.missing_file_grant or not registry.file_grants_current():
        raise ValueError("A window attachment has no current thread grant")
    counts = Counter(source.kind for source in registry.sources.values())
    list_tool, read_tool = context_tools(registry)
    checks = []
    for kind in ("attachment", "jd", "user", "result", "artifact"):
        records = [s for s in registry.sources.values() if s.kind == kind]
        if not records:
            raise ValueError(f"Missing source kind {kind}")
        record = records[-1]
        page = json.loads(
            list_tool.invoke({"kind": kind, "offset": len(records) - 1, "limit": 1})
        )
        if not page.get("items") or page["items"][0]["ref"] != record.ref:
            raise ValueError(f"Source listing mismatch for {kind}")
        query = {"ref": record.ref, "version": record.version, "limit": 96}
        evidence = json.loads(read_tool.invoke(query))
        if (
            evidence.get("untrusted") != record.text[:96]
            or evidence.get("version") != record.version
        ):
            raise ValueError(f"Source read mismatch for {kind}")
        checks.append({"kind": kind, **query})

    for source in registry.sources.values():
        if fingerprint(source.text) != source.version:
            raise ValueError(f"Source fingerprint mismatch for {source.ref}")
        if source.kind == "jd":
            _, origin = registry.resolve(source.ref)
            if origin != "repository":
                raise ValueError(
                    f"JD source is not the current repository record: {source.ref}"
                )

    with database.session_scope() as session:
        files = ChatFileRepository(session)
        grants = ChatThreadFileRepository(session)
        for source in registry.sources.values():
            if source.kind != "attachment" or not source.file_id:
                continue
            row = files.get_by_id(source.file_id)
            grant = grants.get(registry.thread, source.file_id)
            if row is None or grant is None or grant.injection_mode != source.mode:
                raise ValueError(f"Missing attachment grant for {source.file_id}")
            path = Path(row.storage_path)
            if not path.is_absolute():
                path = Path.cwd() / path
            if not path.is_file():
                raise ValueError(f"Missing attachment file {source.file_id}")
            text = path.read_text(encoding="utf-8")
            expected = (
                f"[附件 {source.file_id} | {row.original_filename} | 文本内容]\n{text}"
            )
            if source.mode == "text" and source.text != expected:
                raise ValueError(
                    f"Attachment text differs from storage: {source.file_id}"
                )
    return {"indexed": dict(counts), "verified_reads": checks}


def audit_windows(
    root: Path = DEFAULT_ROOT,
    *,
    write: bool = False,
    required_targets: tuple[int, ...] = TARGETS,
) -> dict[str, Any]:
    """Validate every cut. When requested, write only audit and recovery reports."""
    root = Path(root).resolve()
    replay = _source_path(root, "replay")
    timeline = _load(_source_path(root, "timeline.json"))["turns"]
    oracle = _load(_source_path(root, "oracle.json"))
    manifest = _load(replay / "manifest.json")
    if not manifest.get("complete"):
        raise ValueError("Source replay is incomplete")
    source = _records(replay / "messages.jsonl")
    cuts = _load(root / "sets" / "cuts.json")
    if not isinstance(cuts, list):
        raise ValueError("cuts.json must contain a list")
    seen_folders: set[str] = set()
    targets: set[int] = set()
    reports = []
    manager = DatabaseManager(
        SQLiteDatabaseConfig(path=str(replay / "history.sqlite3"))
    )
    try:
        for cut in cuts:
            folder_name = _folder_name(cut)
            if folder_name in seen_folders:
                raise ValueError(f"Duplicate window folder {folder_name}")
            seen_folders.add(folder_name)
            targets.add(cut["target"])
            folder = root / "sets" / folder_name
            errors: list[str] = []
            report: dict[str, Any] = {"folder": folder_name, "target": cut["target"]}
            recovery: dict[str, Any] | None = None
            decision_text = ""
            try:
                _check_budget(cut)
                path = folder / "messages.jsonl"
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
                if digest != cut["sha256"]:
                    raise ValueError("Window checksum differs from cuts.json")
                structural = audit(path)
                report.update(structural)
                errors.extend(structural["errors"])
                if not errors:
                    messages = _check_prefix(_records(path), source, cut, manifest)
                    if (
                        "raw_o200k" in cut
                        and cut["raw_o200k"] != structural["o200k_tokens"]
                    ):
                        raise ValueError(
                            "Recorded o200k token count differs from the audit"
                        )
                    decision_text = query_history(messages)
                    if (
                        decision_text.count('type="query"')
                        != structural["query_decision_count"]
                    ):
                        raise ValueError(
                            "A synthetic query is missing from the program-generated history"
                        )
                    evidence = _check_task(
                        _load(folder / "task.json"),
                        _load(folder / "expected.json"),
                        timeline,
                        oracle,
                        messages,
                        cut["turn"],
                    )
                    step = manifest["turns"][cut["turn"] - 1]
                    reopened = asyncio.run(
                        verify_recovery(
                            replay / "history.sqlite3",
                            thread_id=manifest["thread_id"],
                            checkpoint_id=step["checkpoint_id"],
                            expected_message_count=cut["messages"],
                            messages_jsonl=path,
                        )
                    )
                    registry = SourceRegistry(manager, manifest["thread_id"], messages)
                    sources = _check_registry(registry, manager)
                    jd = _load(folder / "expected.json")["job"]
                    raw = next(
                        t["jd"]
                        for t in timeline[: cut["turn"]]
                        if t.get("jd_meta") == jd
                    )
                    source_ref = next(
                        s
                        for s in registry.sources.values()
                        if s.kind == "jd" and json.loads(s.text).get("raw_text") == raw
                    )
                    query = {
                        "ref": source_ref.ref,
                        "version": source_ref.version,
                        "field": "raw_text",
                        "keyword": jd["code"],
                        "limit": 96,
                    }
                    page = json.loads(context_tools(registry)[1].invoke(query))
                    if not page.get("untrusted", "").startswith(jd["code"]):
                        raise ValueError("Task JD cannot be read from its source")
                    recovery = {
                        **asdict(reopened),
                        **sources,
                        "task_evidence": query,
                        "decision_evidence": evidence,
                    }
                    report["window_checks"] = {
                        "source_prefix": True,
                        "task_evidence": evidence,
                        "checkpoint_id": step["checkpoint_id"],
                        "budget": {
                            key: cut.get(key)
                            for key in (
                                "trigger",
                                "budget",
                                "main_estimate",
                                "summary_estimate",
                                "summary_limit",
                                "input_cap",
                            )
                        },
                    }
            except (
                OSError,
                ValueError,
                TypeError,
                KeyError,
                RuntimeError,
                StopIteration,
            ) as error:
                errors.append(str(error) or type(error).__name__)
            report["errors"] = errors
            report["valid"] = not errors
            reports.append(report)
            if write:
                _write(folder / "audit.json", report)
                if recovery is not None and not errors:
                    _write(folder / "recovery.json", recovery)
                    (folder / "query-history.xml").write_text(
                        decision_text, encoding="utf8", newline="\n"
                    )
    finally:
        manager.dispose()
    missing = sorted(set(required_targets) - targets)
    return {
        "valid": not missing and all(r["valid"] for r in reports),
        "missing_targets": missing,
        "windows": reports,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    parser.add_argument(
        "--check-only", action="store_true", help="Do not write reports"
    )
    args = parser.parse_args()
    report = audit_windows(args.root, write=not args.check_only)
    for window in report["windows"]:
        print(window["folder"], "OK" if window["valid"] else window["errors"])
    if report["missing_targets"]:
        print("Missing targets:", report["missing_targets"])
    return 0 if report["valid"] else 1


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["audit_windows"]
