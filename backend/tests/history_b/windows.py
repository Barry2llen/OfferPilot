"""Rebuild native, unsummarized histories at the main window's trigger."""

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import httpx
from dotenv import dotenv_values
from langchain_core.messages import HumanMessage
from openai import AsyncOpenAI

from agent.compaction.budget import DefaultContextBudgetPolicy
from db.engine import DatabaseManager
from schemas.config import SQLiteDatabaseConfig
from schemas.model_selection import ThinkingSettings
from tests.history_b import evaluate as replay
from tests.history_b.assemble import save
from tests.history_b.generate import generate_history
from tests.history_b.materials import ROOT
from tests.history_b.window_tasks import build_window_task

WINDOWS = ROOT / "windows"
# Frozen recipe, chosen by complete-turn token weights. Only independent,
# single-company exchanges without a decision or a JD analysis are optional.
_OMIT = {3, 6, 7, 8, 19, 36, 45, 70, 73, 111, 131, 138, 145, 146}
# (shared window in thousands, original turn, optional independent input cap)
CUTS = (
    (64, 9, None),
    (128, 18, None),
    (256, 37, None),
    (512, 75, None),
    (900, 129, None),
    (1000, 136, 922000),
    (1000, 147, None),
)


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf8"))


def select_turns(source: Path, dest: Path) -> None:
    turns = _read(source / "timeline.json")["turns"]
    oracle = _read(source / "oracle.json")
    selected, facts, original = [], [], []
    for n in range(1, CUTS[-1][1] + 1):
        turn, row = turns[n - 1], oracle[n - 1]
        if row["turn"] != n:
            raise ValueError("Timeline and oracle are out of sync")
        if n in _OMIT:
            if (
                row["facts"].get("dialogue_source") != "luna"
                or turn.get("decision")
                or turn.get("jd")
                or row["facts"]["company_round"] != 1
            ):
                raise ValueError(f"Cannot omit protected turn {n}")
            continue
        original.append(n)
        selected.append(turn)
        facts.append(dict(row, turn=len(selected)))
    dest.mkdir(parents=True, exist_ok=False)
    save(dest / "timeline.json", dict(turns=selected))
    save(dest / "oracle.json", facts)
    save(dest / "original_turns.json", original)


async def rebuild(source: Path, dest: Path) -> None:
    select_turns(source, dest)
    await generate_history(
        dest / "timeline.json", dest / "replay", thread_id="history-b-windows"
    )


def export(dest: Path) -> None:
    turns = _read(dest / "timeline.json")["turns"]
    original = _read(dest / "original_turns.json")
    oracle = _read(dest / "oracle.json")
    manifest = _read(dest / "replay/manifest.json")
    raw = (dest / "replay/messages.jsonl").read_bytes().splitlines(keepends=True)
    if not manifest["complete"] or len(turns) != manifest["turn_count"]:
        raise ValueError("Incomplete window timeline")
    rows = []
    for size, old, cap in CUTS:
        turn = original.index(old) + 1
        step = manifest["turns"][turn - 1]
        count = step["message_count"]
        data = b"".join(raw[:count])
        task, expected = build_window_task(turns, oracle, turn)
        folder = dest / "sets" / (f"{size}k-luna" if cap else f"{size}k")
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "messages.jsonl").write_bytes(data)
        save(folder / "task.json", task)
        save(folder / "expected.json", expected)
        model = replay.BASE.model_copy(
            update={
                "context_window_tokens_override": size * 1000,
                "max_input_tokens_override": cap,
            }
        )
        budget = DefaultContextBudgetPolicy(replay.CFG).resolve(model)
        rows.append(
            dict(
                folder=folder.name,
                target=size * 1000,
                turn=turn,
                original_turn=old,
                messages=count,
                sha256=hashlib.sha256(data).hexdigest(),
                thread_id=manifest["thread_id"],
                input_cap=cap,
                budget=budget.available_input_tokens,
                trigger=budget.trigger_input_tokens,
            )
        )
    save(dest / "sets/cuts.json", rows)


def validate_counts(row: dict[str, Any]) -> None:
    for key in ("estimate", "provider"):
        if "main_" + key not in row:
            continue
        main, summary = row["main_" + key], row["summary_" + key]
        if not row["trigger"] <= main <= row["budget"]:
            raise ValueError(f"{row['folder']} main {key}: {main} outside trigger band")
        if main > row["trigger"] * 1.015:
            raise ValueError("Cut is too far above the trigger")
        if (
            summary + row["summary_limit"] + replay.CFG.safety_margin_tokens
            > row["target"]
        ):
            raise ValueError("Summary does not fit its shared window")
        if summary + replay.CFG.safety_margin_tokens > replay.REPLAY_INPUT_LIMIT:
            raise ValueError("Summary exceeds Luna's independent input budget")


class _Probe(replay.Trial):
    """Count the same prepared messages as the replay. Never request generation."""

    provider: AsyncOpenAI | None = None

    async def infer(self, messages, tools, kind, limit):
        reply = await super().infer(messages, tools, kind, limit)
        if self.provider:
            params: dict[str, Any] = dict(
                model=replay.MODEL,
                input=replay._items(messages),
                reasoning={"effort": self.data["effort"]},
            )
            if tools:
                params["tools"] = replay._tools(tools)
            result = await self.provider.responses.input_tokens.count(**params)
            self.data["calls"][-1]["provider"] = result.input_tokens
        return reply


async def calibrate(api: AsyncOpenAI | None) -> None:
    index = WINDOWS / "sets/cuts.json"
    rows = _read(index)
    db = DatabaseManager(
        SQLiteDatabaseConfig(path=str((WINDOWS / "replay/history.sqlite3").resolve()))
    )
    try:
        for row in rows:
            name = row["folder"]
            for mode in ("A", "B-auto"):
                trial = _Probe(
                    db,
                    None,
                    row["target"] // 1000,
                    mode,
                    0,
                    offline=True,
                    window_folder=name,
                )
                trial.provider = api
                trial.raw.append(
                    HumanMessage(content=trial.task, id="history-b-evaluation")
                )
                token = replay.CURRENT.set(trial)
                try:
                    with patch(
                        "agent.compaction.layers.auto.load_chat_model", replay._loader
                    ):
                        messages, tools, limit = await trial.prepare(trial.model)
                    if mode == "A":
                        await trial.infer(messages, tools, "main", limit)
                    elif (
                        not trial.snapshot
                        or trial.snapshot["source_message_count"] != row["messages"]
                    ):
                        raise ValueError("Expected a complete historical replacement")
                finally:
                    replay.CURRENT.reset(token)
                hop = trial.data["hops"][0]
                if (hop["B"], hop["H"]) != (row["budget"], row["trigger"]):
                    raise ValueError("Window mismatch")
                (call,) = trial.data["calls"]
                kind = call["kind"]
                row[kind + "_estimate"] = call["wire_estimate"]
                row[kind + "_limit"] = call["limit"]
                row[kind + "_sha256"] = call["wire_sha256"]
                if api:
                    row[kind + "_provider"] = call["provider"]
                if mode == "A":
                    boundary = max(
                        i
                        for i, m in enumerate(trial.raw[:-1])
                        if isinstance(m, HumanMessage)
                    )
                    row["previous_estimate"] = hop["tokens"] - sum(
                        replay._wire_tokens(replay._items([m]), []) - 3
                        for m in trial.raw[boundary:-1]
                    )
                    if row["previous_estimate"] >= hop["H"]:
                        raise ValueError("Earlier complete turn already triggers")
            row["effort"] = "medium"
            print(
                name,
                row["trigger"],
                row["main_estimate"],
                row["summary_estimate"],
                row.get("main_provider"),
                row.get("summary_provider"),
                flush=True,
            )
            validate_counts(row)
            save(index, rows)
    finally:
        db.dispose()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Create a fresh timeline and replay under windows/",
    )
    parser.add_argument(
        "--provider-count",
        action="store_true",
        help="Count frozen synthetic inputs using Responses input_tokens.count",
    )
    args = parser.parse_args()
    replay.BASE.thinking = ThinkingSettings(type="effort", value="medium")
    if args.rebuild:
        await rebuild(ROOT, WINDOWS)
    # These frozen complete turns were selected at 90%. Only pin the calibration
    # recipe. Independent A/B replays use the current compaction policy.
    with patch.object(
        replay, "CFG", replay.CFG.model_copy(update={"trigger_input_ratio": 0.90})
    ):
        await export_and_calibrate(args.provider_count)


async def export_and_calibrate(provider_count: bool) -> None:
    export(WINDOWS)
    if not provider_count:
        await calibrate(None)
        return
    key = dotenv_values(".env.test", interpolate=False).get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("Missing test key")
    async with AsyncOpenAI(
        api_key=key,
        base_url="https://api.openai.com/v1",
        max_retries=2,
        http_client=httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=180
        ),
    ) as api:
        await calibrate(api)


if __name__ == "__main__":
    asyncio.run(main())
