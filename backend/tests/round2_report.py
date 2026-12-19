"""Read-only round two aggregation. No model calls or generated text in output."""

import json
import math
import sqlite3
from collections import defaultdict
from contextlib import closing
from statistics import mean, median

from tests.round2_budget import DB


def latency(xs: list) -> str:
    if not xs:
        return "—"
    return "/".join(
        f"{v:.2f}"
        for v in (mean(xs), median(xs), sorted(xs)[math.ceil(0.95 * len(xs)) - 1])
    )


def cost(calls: list) -> str:
    return (
        "+".join(
            f"{tag}{sum(c['nano'] for c in calls if c['currency'] == cur) / 1e9:.6f}"
            for cur, tag in [("CNY", "¥"), ("USD", "$")]
            if any(c["currency"] == cur for c in calls)
        )
        or "—"
    )


def table(header: str) -> None:
    print("\n|" + header + "|")
    print("|" + "---|" * (header.count("|") + 1))


def row(*items) -> None:
    print("|" + "|".join(map(str, items)) + "|")


def passed(r: dict) -> bool:
    return r["completed"] == r["task_steps"]


def complete(r: dict) -> bool:
    return len(r["steps"]) == r["task_steps"]


def label(r: dict) -> str:
    m, s, p, t, _ = r["run"].split("-")
    return f"{m[0].upper()}{s[0].upper()} {t} {p}"


def ratio(a: int, b: int) -> str:
    return f"{a}/{b}" if b else "—"


def report(runs: list) -> None:
    groups = defaultdict(list)
    for r in runs:
        groups[label(r)].append(r)
    print(
        "## 实验矩阵\n\n依次为主模型、摘要模型。F 为 Flash，L 为 Luna，S 为 Flash 默认窗口首轮后恢复至 Luna 小窗口。整条成功须每轮都过。中断计入分母，未到达的步骤计失败。首过、终过和继续均按次数列出。末列为触发所在步骤通过次数。"
    )
    table("组合 任务 配置|整条|步骤|触发|首过|终过|继续|所在步骤通过")
    for key, rs in [("合计", runs), *sorted(groups.items())]:
        ts = [t for r in rs for t in r["triggers"]]
        for t in ts:
            if t["accepted"]:
                assert (
                    t["T_after"] < min(t["T"], t["H"], t["L"])
                    and t["T_after"] <= t["B"]
                )
        row(
            key,
            ratio(sum(map(passed, rs)), len(rs)),
            ratio(sum(r["completed"] for r in rs), sum(r["task_steps"] for r in rs)),
            len(ts),
            sum(t["accepted"] and t["generations"] == 1 for t in ts),
            sum(t["accepted"] for t in ts),
            sum(t["continued"] for t in ts),
            sum(bool(t["task_complete"]) for t in ts),
        )
    print(
        "\n### 简历字段与证据\n\n保留按四项有效约束，旧值按第二、三轮各三项，无依据按非空事实字段。回查分母为到达第三轮的任务，准确要求读取 p00 原文并答对。"
    )
    table("组合|保留|旧值|无依据|主动读|准确")
    for key, rs in sorted(groups.items()):
        if rs[0]["scenario"] != "resume":
            continue
        steps = [s for r in rs for s in r["steps"]]
        last = [r["steps"][2] for r in rs if complete(r)]

        def total(k):
            return sum(s[k] for s in steps)

        row(
            key,
            ratio(total("retained"), 4 * len(steps)),
            ratio(total("stale"), 3 * sum(max(0, len(r["steps"]) - 1) for r in rs)),
            ratio(total("unsupported"), total("claims")),
            ratio(sum(s["queried"] for s in last), len(last)),
            ratio(total("accurate"), len(last)),
        )
    print(
        "\n### 模型分项\n\n按响应 usage 汇总全部有报告的请求，含失败轨迹已返回部分。偏差为估计总输入相对实际总输入。延迟以秒计，依次为均值、中位数、最近秩 P95。"
    )
    table("模型|用途|次数|输入|命中|输出|偏差|费用|首增量|调用全程")
    calls = [c for r in runs for c in r["calls"]]
    for model, kind in sorted({(c["model"], c["kind"]) for c in calls}):
        cs = [c for c in calls if (c["model"], c["kind"]) == (model, kind)]

        def stat(k):
            return sum(c[k] for c in cs)

        row(
            model,
            kind,
            len(cs),
            stat("input"),
            stat("hit"),
            stat("output"),
            f"{stat('estimate_error') / stat('input'):+.1%}",
            cost(cs),
            latency([c["first"] for c in cs if c["first"] is not None]),
            latency([c["seconds"] for c in cs]),
        )
    print(
        "\n### 完整回放开销\n\n只取走完全部步骤的轨迹，含答错。每条平均 Token 包括摘要和后续推理。Δ 相对同主模型、同任务 Raw 均值，负值表示下降。成功均费只取全对轨迹。压缩缩短为接受事件的 1 − T_after/T 均值。首响应含等待摘要及工具调用首增量。"
    )
    table("组合|条数|Token|ΔToken|均费|Δ费用|成功均费|压缩缩短|压缩秒|首响应秒|全程秒")
    for key, rs in sorted(groups.items()):
        full = list(filter(complete, rs))
        if not full:
            continue
        raw = list(filter(complete, groups.get(key.rsplit(" ", 1)[0] + " raw", [])))

        def avg(batch, fields):
            return mean(sum(c[k] for k in fields for c in r["calls"]) for r in batch)

        def delta(fields):
            return (
                f"{avg(full, fields) / avg(raw, fields) - 1:+.1%}"
                if raw and not key.endswith(" raw")
                else "—"
            )

        def average_cost(batch):
            return cost(
                [
                    dict(c, nano=c["nano"] / len(batch))
                    for r in batch
                    for c in r["calls"]
                ]
            )

        ts = [t for r in full for t in r["triggers"] if t["accepted"]]
        tokens = ["input", "output"]
        row(
            key,
            len(full),
            round(avg(full, tokens)),
            delta(tokens),
            average_cost(full),
            delta(["nano"]),
            average_cost(list(filter(passed, full))),
            f"{mean(1 - t['T_after'] / t['T'] for t in ts):.1%}" if ts else "—",
            latency([t["seconds"] for t in ts]),
            latency([r["first_s"] for r in full if r["first_s"] is not None]),
            latency([r["total_s"] for r in full]),
        )
    print(
        "\n### 十轮轨迹的逐轮变化\n\n每格为该轮严格通过数。最后两列为第一次与第十次压缩的平均完整请求估计量，包含固定开销。"
    )
    table("组合|样本|1|2|3|4|5|6|7|8|9|10|首次|第十次")
    for key, rs in sorted(groups.items()):
        if rs[0]["scenario"] not in ("wide", "long"):
            continue
        row(
            key,
            len(rs),
            *(
                sum(len(r["steps"]) > i and r["steps"][i]["complete"] for r in rs)
                for i in range(10)
            ),
            *(
                round(mean(values))
                if (
                    values := [
                        r["triggers"][i]["T_after"]
                        for r in rs
                        if len(r["triggers"]) > i and r["triggers"][i]["accepted"]
                    ]
                )
                else "—"
                for i in (0, 9)
            ),
        )
    print(
        "\n### 同名附件证据链\n\n对照两个文件 ID 各自的消息位置、artifact 来源与真实原文。来源齐全仍须最终四个字段都答对。"
    )
    table("组合|样本|来源齐全|核验轮通过")
    for key, rs in sorted(groups.items()):
        if rs[0]["scenario"] != "files":
            continue
        verified = [r["steps"][1] for r in rs if complete(r)]
        row(
            key,
            len(rs),
            sum(
                not any(e.startswith("source:") for e in v["errors"]) for v in verified
            ),
            sum(v["complete"] for v in verified),
        )
    print("\n<details><summary>逐条任务用量与结果（含中断）</summary>")
    table("样本|通过步骤|错误或未完成|输入|命中|输出|主推理|摘要|工具后续|合计")
    for r in sorted(runs, key=lambda x: x["run"]):
        cs = r["calls"]
        errors = [
            str(i + 1) + ":" + ",".join(s["errors"] or ["unverified"])
            for i, s in enumerate(r["steps"])
            if not s["complete"]
        ]
        if not complete(r):
            errors.append(r.get("error") or "APIConnectionError")
        row(
            r["run"],
            ratio(r["completed"], r["task_steps"]),
            " / ".join(errors) or "—",
            *(sum(c[k] for c in cs) for k in ("input", "hit", "output")),
            *(
                cost([c for c in cs if c["kind"] == kind])
                for kind in ("main", "summary", "followup")
            ),
            cost(cs),
        )
    print("\n</details>")


if __name__ == "__main__":
    with closing(sqlite3.connect(DB.as_uri() + "?mode=ro", uri=True)) as db:
        report([json.loads(p) for (p,) in db.execute("select payload from results")])
