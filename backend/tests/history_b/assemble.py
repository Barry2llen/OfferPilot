"""Compile frozen recruiting sources and a private event ledger separately."""

import argparse
import json
import re
from pathlib import Path

from tests.history_b.materials import MODEL, ROOT, spec


def split_pages(text: str, company: str) -> tuple[str, str]:
    text = text.strip().removesuffix("---NEXT---").strip()
    marker = re.search(r"(?m)^\s*---\s*NEXT\s*---\s*$", text)
    if marker:
        return text[: marker.start()].strip(), text[marker.end() :].strip()
    divider = re.search(r"(?m)^---[ \t]*$", text)
    if divider and 0.22 < divider.start() / len(text) < 0.57:
        return text[: divider.start()].strip(), text[divider.end() :].strip()
    candidates = []
    for m in re.finditer(r"(?m)^.{5,96}$", text):
        line = m.group().strip(" #*")
        if not 0.18 < m.start() / len(text) < 0.63 or line.endswith(
            ("。", "？", "?", "；")
        ):
            continue
        score = (
            6 * ("面经" in line)
            + 4 * (company in line)
            + 3 * ("我" in line)
            + 3 * ("面试" in line)
            + 3 * ("技术面" in line)
            + 2 * ("复盘" in line)
            + 2 * ("：" in line)
        )
        if line.startswith(("答", "问", "Q", "A：", "A:")):
            continue
        if score >= 5:
            candidates.append((score, -m.start()))
    if not candidates:
        paragraph = re.search(r"(?m)^我.{30,}", text)
        if paragraph and 0.20 < paragraph.start() / len(text) < 0.60:
            return text[: paragraph.start()].strip(), text[paragraph.start() :].strip()
        raise ValueError(f"No interview title for {company}")
    start = -max(candidates)[1]
    return text[:start].rstrip(" \n-"), text[start:].strip()


def load_sources(folder: Path, count: int) -> list[dict]:
    def read(i: int, part: int) -> str:
        data = json.loads((folder / f"{i:03}-{part}.json").read_text(encoding="utf8"))
        if (
            data["source"] != spec(i)
            or data["model"] != MODEL
            or data["effort"] != "low"
            or data["finish"] != "stop"
        ):
            raise ValueError(f"Wrong source metadata at {i}-{part}")
        return data["text"].strip()

    rows = []
    for i in range(count):
        meta = spec(i)
        job, interview = split_pages(read(i, 1), meta["company"])
        if min(len(job), len(interview)) < 500:
            raise ValueError(f"Short materials for {i}")
        rows.append(
            dict(
                **meta,
                job=job,
                interview=interview,
                article=read(i, 0),
                exercise=read(i, 2) if i % 3 == 0 else "",
            )
        )
    return rows


def save(path: Path, data: object) -> None:
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )


def assemble(root: Path, count: int) -> None:
    from tests.history_b.story import build

    sources = load_sources(root / "sources", count)
    turns = build(sources)
    by_jd = {s["job"]: spec(i) for i, s in enumerate(sources)}
    private = []
    for number, turn in enumerate(turns, 1):
        state = turn.pop("_facts")
        source_index = state["last_source_index"]
        if (
            not turn.get("decision")
            and not turn.get("jd")
            and state["stage"] == -1
            and {"job", "interview", "article"}.issubset(state["keys"])
        ):
            pair = json.loads(
                (root / "pairs" / f"{source_index:03}.json").read_text(encoding="utf8")
            )
            if (
                pair["model"] != MODEL
                or pair["effort"] != "low"
                or pair["index"] != source_index
            ):
                raise ValueError(f"Unexpected dialogue metadata at {source_index}")
            turn.update(user=pair["user"], answer=pair["answer"])
            state["dialogue_source"] = "luna"
        if turn.get("jd"):
            turn["jd_meta"] = by_jd[turn["jd"]]
            if turn["jd"] not in turn["user"]:
                raise ValueError(f"Turn {number} analyzes a JD the user did not paste")
        private.append(dict(turn=number, facts=state))
    save(root / "oracle.json", private)
    save(root / "timeline.json", {"turns": turns})
    print(len(turns), "turns from", count, "employments")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--count", type=int, required=True)
    args = p.parse_args()
    assemble(args.root, args.count)


__all__ = ["load_sources", "assemble", "save", "split_pages"]
