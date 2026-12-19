"""Offline aggregation of the six long-history task replays."""

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from statistics import mean, median
from typing import Any

from tests.history_b.assemble import save
from tests.history_b.materials import ROOT


def load(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def outcomes(root: Path):
    for size in (64, 128, 256, 512, 900, 1000):
        mode = "manual" if size < 256 else "auto"
        for rep in range(11, 14):
            for group, method in (
                ("raw", "raw"),
                ("default", "default"),
                ("summary", mode),
                ("default32", "default"),
                ("summary32", mode),
                ("hint", mode),
                ("evidence", mode),
            ):
                if group == "raw" and size == 1000:
                    continue
                path = root / "evaluation" / f"{size}-{method}-{rep}.json"
                r = load(path)
                if group in ("hint", "evidence"):
                    if not r["hops"][0].get("summary"):
                        continue
                    r = load(path.with_suffix(f".{group}.json"))
                else:
                    for suffix in (
                        ".extended.json",
                        ".long.json",
                        ".extended.retry.json",
                    ):
                        other = path.with_suffix(suffix)
                        if not other.exists():
                            continue
                        if not group.endswith("32") and r.get("error") == "hop_limit":
                            break
                        r = load(other)
                if not r["complete"] and r.get("error") not in (
                    "hop_limit",
                    "ContextCompactionError",
                ):
                    raise ValueError(
                        f"Unfinished or interrupted trial: {group}/{size}/{rep}"
                    )
                yield group, r


def inspect_result(root: Path, group: str, r: dict) -> dict:
    folder = root / "sets" / f"{r['size']}k"
    exp = load(folder / "expected.json")
    jd = exp["job"]
    approved = set()
    for line in (folder / "messages.jsonl").read_bytes().splitlines():
        m = json.loads(line)
        if m["type"] == "tool" and m["data"]["name"] == "analyze_job_description":
            doc = m["data"]["artifact"]["detail"]["raw_text"]
            if jd["code"] in doc[:250]:
                approved.add(doc)
    assert len(approved) == 1
    doc = approved.pop()
    # The same page can be read via a pasted user message, JD, tool output or artifact.
    found = False
    kinds = Counter()
    misses = Counter()
    for x in r["reads"]:
        page = json.loads(x["page"])
        if x["name"] == "list_context_sources":
            kinds["list"] += 1
            if not page.get("items"):
                misses[x["args"].get("kind", "")] += 1
        else:
            kinds["read"] += 1
            if page.get("error"):
                kinds["read_error"] += 1
            text = page.get("untrusted", "").replace("\\n", "\n")
            if doc[:60] in text and "薪" in text and "远程" in text:
                found = True
    calls = [c for c in r["calls"] if "usage" in c]
    summary = [c for c in calls if c["kind"] == "summary"]
    main = [c for c in calls if c["kind"] != "summary"]
    h = r["hops"][0]
    trace = h["trace"]
    text = r.get("answer") or ""
    return dict(
        group=group,
        size=r["size"],
        rep=r["rep"],
        answer_hash=hashlib.sha256(text.encode()).hexdigest() if text else None,
        returned=r["complete"],
        error=r.get("error"),
        verified=found,
        lists=kinds["list"],
        reads=kinds["read"],
        read_errors=kinds["read_error"],
        empty=dict(misses),
        main_count=len(main),
        summary_count=len(summary),
        before=trace.get("T"),
        after=trace.get("T_after"),
        window=r.get("window"),
        accepted=bool(h.get("summary")),
        first_input=main[0]["usage"]["input_tokens"] if main else None,
        inputs=sum(c["usage"]["input_tokens"] for c in calls),
        cached=sum(c["usage"]["input_tokens_details"]["cached_tokens"] for c in calls),
        outputs=sum(c["usage"]["output_tokens"] for c in calls),
        summary_seconds=sum(c["seconds"] for c in summary),
        summary_tokens=sum(c["usage"]["total_tokens"] for c in summary),
        total=sum(c["usage"]["total_tokens"] for c in calls),
    )


def main(root: Path) -> None:
    rows = [inspect_result(root, g, r) for g, r in outcomes(root)]
    save(root / "evaluation" / "metrics.json", rows)
    for g in dict.fromkeys(r["group"] for r in rows):
        group = [r for r in rows if r["group"] == g]
        print(
            g,
            "n",
            len(group),
            "errors",
            Counter(r["error"] for r in group),
            "returned",
            sum(r["returned"] for r in group),
            "jd",
            sum(r["verified"] for r in group),
            "total",
            sum(r["total"] for r in group),
            "cached",
            sum(r["cached"] for r in group),
        )
        print(
            "  ",
            [
                (k, sum(r[k] for r in group))
                for k in (
                    "lists",
                    "reads",
                    "read_errors",
                    "summary_count",
                    "main_count",
                )
            ],
        )
        if g == "summary":
            ok = [r for r in group if r["accepted"]]
            print(
                "shrink",
                mean(1 - r["after"] / r["before"] for r in ok),
                "p50",
                median(r["summary_seconds"] for r in group),
            )
        for size in sorted(set(r["size"] for r in group)):
            s = [r for r in group if r["size"] == size]
            print(
                size,
                sum(r["returned"] for r in s),
                sum(r["verified"] for r in s),
                round(mean(r["total"] for r in s)),
                [r["first_input"] for r in s],
            )


def step_report(folder: Path) -> list[dict]:
    """Group completed and failed live trials without mixing different step limits."""
    groups: dict[tuple, list[dict]] = {}
    for path in sorted(folder.glob("*.json")):
        row = load(path)
        if row.get("offline") or "steps_used" not in row:
            continue
        if not row["complete"] and not row.get("error"):
            raise ValueError(f"Unfinished trial: {path.name}")
        window = row.get("window_folder") or f"{row['size']}k"
        key = (row["mode"], row["effort"], row["step_limit"])
        for label in (window, "all"):
            groups.setdefault((*key, label), []).append(row)
    if not groups:
        raise ValueError(f"No live step metrics in {folder}")
    result = []
    for (mode, effort, limit, window), trials in sorted(groups.items()):
        answers = [r["answer_step"] for r in trials if r["complete"]]
        used = [r["steps_used"] for r in trials]
        result.append(
            dict(
                mode=mode,
                effort=effort,
                window=window,
                step_limit=limit,
                trials=len(trials),
                answers=len(answers),
                answered_by_12=sum(n <= 12 for n in answers),
                step_exhaustions=sum(r.get("error") == "hop_limit" for r in trials),
                mean_steps=mean(used),
                median_steps=median(used),
                max_steps=max(used),
                median_answer_step=median(answers) if answers else None,
                tool_calls=sum(r["tool_calls"] for r in trials),
                summary_calls=sum(r["summary_calls"] for r in trials),
                retries=sum(r["retries"] for r in trials),
            )
        )
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--steps-dir", type=Path)
    args = parser.parse_args()
    if args.steps_dir:
        print(json.dumps(step_report(args.steps_dir), indent=2))
    else:
        main(ROOT)
__all__ = ["inspect_result", "outcomes"]
