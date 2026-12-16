"""Validate each independent export against the live checkpoint and real read tools."""

import asyncio
import hashlib
import json
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from typing import Any

from langchain_core.messages import messages_from_dict

from agent.compaction.retrieval import context_tools
from agent.compaction.sources import SourceRegistry
from db.engine import DatabaseManager
from schemas.config import SQLiteDatabaseConfig
from tests.history_b.assemble import save
from tests.history_b.audit import audit
from tests.history_b.generate import verify_recovery
from tests.history_b.materials import ROOT


def _load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def _check_sources(registry: SourceRegistry) -> dict:
    if registry.missing_file_grant:
        raise ValueError("Missing file grant")
    list_tool, read_tool = context_tools(registry)
    counts = Counter(s.kind for s in registry.sources.values())
    checks = []
    for kind in ("attachment", "jd", "user", "result", "artifact"):
        records = [s for s in registry.sources.values() if s.kind == kind]
        if not records:
            raise ValueError(f"Missing {kind}")
        offset = len(records) - 1
        page = json.loads(list_tool.invoke({"kind": kind, "offset": offset}))
        item = page["items"][0]
        record = records[offset]
        query = dict(ref=item["ref"], version=item["version"], limit=96)
        evidence = json.loads(read_tool.invoke(query))
        if record.ref != item["ref"] or evidence.get("untrusted") != record.text[:96]:
            raise ValueError(f"Read mismatch for {kind}")
        checks.append(dict(kind=kind, **query))
    return dict(indexed=dict(counts), verified_reads=checks)


def certify(root: Path) -> None:
    replay = root / "replay"
    index = _load(replay / "manifest.json")
    if not index["complete"]:
        raise ValueError("Incomplete replay")
    db_path = replay / "history.sqlite3"
    manager = DatabaseManager(SQLiteDatabaseConfig(path=str(db_path.resolve())))
    thread = index["thread_id"]
    oracle = _load(root / "oracle.json")
    timeline = _load(root / "timeline.json")["turns"]
    output = root / "sets"
    try:
        for cut in _load(output / "cuts.json"):
            n = cut["turn"]
            step = index["turns"][n - 1]
            folder = output / f"{cut['target'] // 1000}k"
            path = folder / "messages.jsonl"
            if hashlib.sha256(path.read_bytes()).hexdigest() != cut["sha256"]:
                raise ValueError(f"Export checksum mismatch at turn {n}")
            check = audit(path)
            save(folder / "audit.json", check)
            if check["errors"] or step["message_count"] != cut["messages"]:
                raise ValueError(f"Invalid export {n}: {check['errors'][:3]}")
            recovery = asyncio.run(
                verify_recovery(
                    db_path,
                    thread_id=thread,
                    checkpoint_id=step["checkpoint_id"],
                    expected_message_count=cut["messages"],
                    messages_jsonl=path,
                )
            )
            messages = messages_from_dict(
                [json.loads(x) for x in path.read_bytes().splitlines()]
            )
            reg = SourceRegistry(manager, thread, messages)
            reads = _check_sources(reg)
            facts = oracle[n - 1]["facts"]
            # User-provided decisions take precedence over generator defaults.
            if not facts.get("decisions"):
                facts["primary_track"] = None
                facts["secondary_track"] = None
            if facts.get("timeline_stage") == "从暂停状态恢复":
                facts["job_search_status"] = "已恢复准备，实际投递是否恢复待确认"
            decisions = [t["decision"] for t in timeline[:n] if t.get("decision")]
            chosen = decisions[-1]
            jds = [t["jd_meta"] for t in timeline[:n] if "jd_meta" in t]
            if (
                len(jds) != recovery.analysis_count
                or len(decisions) != check["query_decision_count"]
            ):
                raise ValueError("Missing decisions or structured results")
            jd = jds[len(jds) // 2]
            raw = next(t["jd"] for t in timeline[:n] if t.get("jd_meta") == jd)
            source = next(
                s
                for s in reg.sources.values()
                if s.kind == "jd" and json.loads(s.text)["raw_text"] == raw
            )
            query = dict(
                ref=source.ref,
                version=source.version,
                field="raw_text",
                keyword=jd["code"],
                limit=96,
            )
            page = json.loads(context_tools(reg)[1].invoke(query))
            if not page.get("untrusted", "").startswith(jd["code"]):
                raise ValueError("The requested JD could not be retrieved")
            reads["task_evidence"] = query
            task = (
                "接着上次的求职准备。先说我现在的项目主线和投递状态，没明确的请标为待确认。核对最新简历里订单创建和支付回调各有什么证据，哪些结论不能外推。"
                f"再找出我对「{chosen['question']}」的选择和备注。请通过历史工具回查已分析的 {jd['code']} 原始招聘页，"
                "列出公司、工作地、税前月薪范围和每周最多远程天数。区分招聘要求和个人面经，不要重新发起分析。"
            )
            save(folder / "task.json", dict(user=task))
            save(
                folder / "expected.json",
                dict(
                    state=facts,
                    choice=chosen["labels"][chosen["selected"]],
                    note=chosen.get("note"),
                    job=jd,
                    salary_max_k=jd["base"] + 5,
                ),
            )
            save(folder / "recovery.json", dict(**asdict(recovery), **reads))
            print(
                n,
                cut["target"],
                check["estimated_tokens"],
                check["o200k_tokens"],
                recovery,
                flush=True,
            )
    finally:
        manager.dispose()


if __name__ == "__main__":
    certify(ROOT)

__all__ = ["certify"]
