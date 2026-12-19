"""Export complete-turn prefixes and optionally measure the raw wire input on Luna."""

import argparse
import asyncio
import hashlib
import json
import re
from pathlib import Path
from typing import Any, cast

import httpx
import tiktoken
from dotenv import dotenv_values
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    convert_to_openai_messages,
    messages_from_dict,
)
from openai import APIConnectionError, AsyncOpenAI, BadRequestError
from openai.types.chat import ChatCompletionMessageParam

from tests.history_b.assemble import save
from tests.history_b.materials import MODEL, ROOT

TARGETS = (64000, 128000, 256000, 512000, 900000, 1000000)


def boundaries(messages: list[BaseMessage]) -> list[tuple[int, int]]:
    """Keep assistant-completed turns. Do not count the hidden artifact as input."""
    enc = tiktoken.get_encoding("o200k_base")
    total = 3
    ends = []
    for i, m in enumerate(messages, 1):
        wire = convert_to_openai_messages([m])[0]
        total += 3
        for v in wire.values():
            if v is not None:
                value = (
                    v
                    if isinstance(v, str)
                    else json.dumps(v, ensure_ascii=False, separators=(",", ":"))
                )
                total += len(enc.encode_ordinary(value))
        if i == len(messages) or isinstance(messages[i], HumanMessage):
            if not isinstance(m, AIMessage) or m.tool_calls:
                raise ValueError(f"Unfinished turn at {i}")
            ends.append((i, total))
    return ends


def export(path: Path, dest: Path) -> list[dict[str, Any]]:
    raw = path.read_bytes().splitlines()
    messages = messages_from_dict([json.loads(line) for line in raw])
    ends = boundaries(messages)
    if ends[-1][1] < TARGETS[-1] * 0.99:
        raise ValueError(f"Only {ends[-1][1]} estimated tokens")
    dest.mkdir(parents=True, exist_ok=True)
    index = []
    for target in TARGETS:
        turn, (n, length) = min(
            enumerate(ends, 1), key=lambda pair: abs(pair[1][1] - target)
        )
        if abs(length - target) > 0.06 * target:
            raise ValueError(f"No nearby complete turn for {target}, nearest {length}")
        folder = dest / f"{target // 1000}k"
        folder.mkdir(exist_ok=True)
        data = b"\n".join(raw[:n]) + b"\n"
        (folder / "messages.jsonl").write_bytes(data)
        row = dict(
            target=target,
            turn=turn,
            messages=n,
            raw_o200k=length,
            sha256=hashlib.sha256(data).hexdigest(),
        )
        index.append(row)
    save(dest / "cuts.json", index)
    return index


async def measure(dest: Path) -> None:
    """Opt in only for locally built synthetic histories, never for user sessions."""
    key = dotenv_values(".env.test", interpolate=False).get("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("Missing test key")
    rows = json.loads((dest / "cuts.json").read_text(encoding="utf8"))
    async with AsyncOpenAI(
        api_key=key,
        base_url="https://api.openai.com/v1",
        max_retries=0,
        http_client=httpx.AsyncClient(
            trust_env=False, follow_redirects=False, timeout=300
        ),
    ) as api:

        async def verify(row: dict):
            folder = dest / f"{row['target'] // 1000}k"
            receipt = folder / "usage.json"
            refusal = folder / "capacity.json"
            if (
                refusal.is_file()
                and json.loads(refusal.read_text(encoding="utf8"))["sha256"]
                == row["sha256"]
            ):
                return
            if (
                receipt.is_file()
                and json.loads(receipt.read_text(encoding="utf8"))["sha256"]
                == row["sha256"]
            ):
                return
            data = (folder / "messages.jsonl").read_bytes()
            if hashlib.sha256(data).hexdigest() != row["sha256"]:
                raise ValueError("History changed after export")
            history = messages_from_dict(
                [json.loads(line) for line in data.splitlines()]
            )
            wire = convert_to_openai_messages(history)
            wire.append({"role": "user", "content": "仅回复 OK。"})
            for attempt in range(4):
                try:
                    reply = await api.chat.completions.create(
                        model=MODEL,
                        reasoning_effort="low",
                        store=False,
                        max_completion_tokens=256,
                        messages=cast(list[ChatCompletionMessageParam], wire),
                    )
                    if not reply.usage:
                        raise RuntimeError("Missing usage")
                    save(
                        receipt,
                        dict(
                            model=reply.model,
                            effort="low",
                            sha256=row["sha256"],
                            usage=reply.usage.model_dump(),
                            finish=reply.choices[0].finish_reason,
                        ),
                    )
                    print(row["target"], reply.usage.prompt_tokens, flush=True)
                    return
                except BadRequestError as exc:
                    if exc.code != "context_length_exceeded":
                        raise
                    save(refusal, capacity_record(row, str(exc)))
                    return
                except APIConnectionError as exc:
                    if (
                        not isinstance(exc.__cause__, httpx.ConnectError)
                        or attempt == 3
                    ):
                        raise
                    await asyncio.sleep(2**attempt)

        await asyncio.gather(*(verify(row) for row in rows))


def capacity_record(row: dict, error: str) -> dict:
    counts = re.search(r"limit of (\d+) tokens.*?resulted in (\d+) tokens", error)
    if not counts:
        raise ValueError("No provider token counts in capacity response")
    return dict(
        model=MODEL,
        effort="low",
        sha256=row["sha256"],
        code="context_length_exceeded",
        limit=int(counts[1]),
        input_tokens=int(counts[2]),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--measure-synthetic", action="store_true")
    args = p.parse_args()
    dest = ROOT / "sets"
    print(export(ROOT / "replay" / "messages.jsonl", dest))
    if args.measure_synthetic:
        asyncio.run(measure(dest))

__all__ = ["export", "boundaries", "measure", "TARGETS"]
