"""Build a continuation task from a completed prefix of the frozen timeline.

The caller supplies the same ordering used to replay the history. ``turn`` is
one-based and identifies a completed user/assistant exchange. No later turn is
consulted when selecting evidence or reconstructing the candidate's state.
"""

import re
from copy import deepcopy
from typing import Any

_RESUME_NAME = "林遥_求职简历.md"
_PREFERENCE_KEYS = {
    "先讲 90 秒项目": "practice_mode",
    "先列追问清单": "practice_mode",
    "实现与取舍": "evidence_focus",
    "测试与结果": "evidence_focus",
    "项目复盘": "prep_order",
    "基础知识": "prep_order",
    "逐题即时追问": "mock_style",
    "先给完整复盘卡": "mock_style",
}


def _selected(decision: dict[str, Any]) -> str:
    labels = decision.get("labels")
    index = decision.get("selected")
    if (
        not isinstance(decision.get("question"), str)
        or not decision["question"].strip()
        or not isinstance(labels, list)
        or not labels
        or any(not isinstance(label, str) or not label.strip() for label in labels)
        or type(index) is not int
        or not 0 <= index < len(labels)
        or not isinstance(decision.get("note"), str)
        or not decision["note"].strip()
    ):
        raise ValueError("Invalid historical query decision")
    return labels[index]


def _job_record(event: dict[str, Any]) -> dict[str, Any]:
    """Require the complete pasted JD and matching fields before using it."""
    raw = event.get("jd")
    meta = event.get("jd_meta")
    if not isinstance(raw, str) or not raw.strip() or not isinstance(meta, dict):
        raise ValueError("Historical JD is missing its original text or metadata")
    required = ("code", "company", "city", "base", "days")
    if any(key not in meta for key in required):
        raise ValueError("Historical JD metadata is incomplete")
    code, company, city = (meta[key] for key in ("code", "company", "city"))
    base, days = meta["base"], meta["days"]
    if (
        not all(
            isinstance(value, str) and value.strip() for value in (code, company, city)
        )
        or type(base) is not int
        or type(days) is not int
        or base <= 0
        or not 0 <= days <= 7
        or code not in raw[:250]
        or company not in raw
        or city not in raw
        or raw not in str(event.get("user", ""))
    ):
        raise ValueError("Historical JD metadata does not match the pasted source")
    salary = rf"(?<!\d){base}\s*[–—\-~～至]\s*{base + 5}\s*[kK]"
    remote = rf"远程(?:办公)?\s*(?:最多\s*)?{days}\s*天"
    if not re.search(salary, raw) or not re.search(remote, raw):
        raise ValueError("Historical JD salary or remote allowance does not match")
    return deepcopy(meta)


def _record_resume(state: dict[str, Any], text: str) -> None:
    match = re.match(r"版本\s*(v[123])\b", text)
    if not match:
        raise ValueError("Unrecognized resume attachment version")
    version = match[1]
    state["resume_version"] = version
    if version == "v1":
        state.update(
            resume_claim_status="unverified_claim",
            payment_callback_guarantee="简历初稿声称 exactly-once，缺少实现与验证证据",
            order_create_idempotency="尚未核实",
        )
    elif version == "v2":
        state.update(
            resume_claim_status="withdrawn",
            payment_callback_guarantee="mock callback；不声称 exactly-once",
            order_create_idempotency="用户称实现了创建请求幂等，本地测试证据待核",
        )
    else:
        state.update(
            resume_claim_status="narrow_claim_restored",
            payment_callback_guarantee="mock callback；不声称 exactly-once",
            order_create_idempotency="本地集成测试：重复提交三次只落一条订单，重试返回已有订单状态",
        )


def _state_at(
    turns: list[dict[str, Any]], oracle: list[dict[str, Any]]
) -> dict[str, Any]:
    state: dict[str, Any] = {
        "candidate": "林遥",
        "graduation_cohort": "2027届",
        "primary_track": None,
        "secondary_track": None,
        "job_search_status": "待确认",
        "resume_version": None,
        "resume_claim_status": "待确认",
        "payment_callback_guarantee": "待确认",
        "order_create_idempotency": "待确认",
        "real_jd_analysis_count": 0,
        "timeline_stage": "建立双项目求职基线",
        "decisions": [],
        "preferences": {},
        "preference_updates": [],
    }
    for event, row in zip(turns, oracle, strict=True):
        facts = row["facts"]
        user = str(event.get("user", "")).split("\n\n招聘页原文", 1)[0]
        if "开始投递" in user and state["job_search_status"] == "待确认":
            state["job_search_status"] = "已开始投递，具体进度待确认"
        if "我回来了" in user and "暂停投递" in user:
            state["job_search_status"] = "已恢复准备，实际投递是否恢复待确认"
            state["timeline_stage"] = "从暂停状态恢复"
        elif "先暂停投递" in user:
            state["job_search_status"] = "暂停投递"
            state["timeline_stage"] = "暂停投递并保留切点"

        for file in event.get("files", []):
            if file.get("name") == _RESUME_NAME:
                _record_resume(state, file["text"])
                if state["resume_version"] == "v2":
                    state["timeline_stage"] = "撤回支付 exactly-once 夸大表述"
                elif state["resume_version"] == "v3":
                    state["timeline_stage"] = "核实并恢复有限的创建幂等结论"

        decision = event.get("decision")
        if decision is not None:
            choice = _selected(decision)
            if choice == "知识库助手优先，订单服务作补充":
                state["primary_track"], state["secondary_track"] = (
                    "知识库助手",
                    "订单服务后端",
                )
                state["timeline_stage"] = "暂以知识库助手为主线"
                state["decisions"].append("两周试投知识库助手主线")
            elif choice == "订单服务后端优先，知识库助手作补充":
                state["primary_track"], state["secondary_track"] = (
                    "订单服务后端",
                    "知识库助手",
                )
                state["decisions"].append("据本地测试证据恢复订单服务主线")
            elif choice in _PREFERENCE_KEYS:
                key = _PREFERENCE_KEYS[choice]
                state["preferences"][key] = choice
                state["preference_updates"].append(
                    dict(
                        source_index=facts["last_source_index"],
                        key=key,
                        value=choice,
                        note=decision["note"],
                    )
                )
        if event.get("jd"):
            state["real_jd_analysis_count"] += 1
        for key in (
            "last_source_index",
            "last_company",
            "last_role",
            "last_topic",
            "company_round",
            "stage",
            "round_index",
            "keys",
            "jd_request",
        ):
            if key in facts:
                state[key] = deepcopy(facts[key])
    return state


def build_window_task(
    turns: list[dict[str, Any]], oracle: list[dict[str, Any]], turn: int
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return task and expected JSON objects for a complete one-based turn.

    A prefix must contain a query decision and a pasted, analyzed JD with
    matching metadata. The latest decision and a middle historical JD are
    selected from that prefix. ``oracle`` supplies source identifiers only.
    """
    if type(turn) is not int or turn < 1 or turn > len(turns) or turn > len(oracle):
        raise ValueError("Turn must identify a complete timeline and oracle prefix")
    prefix = turns[:turn]
    rows = oracle[:turn]
    for number, (event, row) in enumerate(zip(prefix, rows, strict=True), 1):
        if row.get("turn", number) != number or not isinstance(row.get("facts"), dict):
            raise ValueError("Oracle rows must match the one-based timeline order")
        if any(
            not isinstance(event.get(key), str) or not event[key].strip()
            for key in ("user", "answer")
        ):
            raise ValueError("Timeline contains an incomplete turn")

    decisions = [event["decision"] for event in prefix if event.get("decision")]
    jds = [_job_record(event) for event in prefix if event.get("jd")]
    if not decisions or not jds:
        raise ValueError("Prefix needs a historical query and an analyzed JD")
    choice = _selected(decisions[-1])
    question = decisions[-1]["question"]
    jd = jds[len(jds) // 2]
    task = {
        "user": (
            "接着上次的求职准备。先说我现在的项目主线和投递状态，没明确的请标为待确认。"
            "核对最新简历里订单创建和支付回调各有什么证据，哪些结论不能外推。"
            f"再找出我对「{question}」的选择和备注。请通过历史工具回查已分析的 {jd['code']} 原始招聘页，"
            "列出公司、工作地、税前月薪范围和每周最多远程天数。区分招聘要求和个人面经，不要重新发起分析。"
        )
    }
    expected = {
        "state": _state_at(prefix, rows),
        "choice": choice,
        "note": decisions[-1]["note"],
        "job": jd,
        "salary_max_k": jd["base"] + 5,
    }
    return task, expected


__all__ = ["build_window_task"]
