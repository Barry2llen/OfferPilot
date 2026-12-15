"""Round two only. Amounts in billionths of the provider currency."""

import json
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path

FLASH = "deepseek-flash"
LUNA = "gpt-6-luna"
CAP = {FLASH: 5_000_000_000, LUNA: 10_000_000_000}
DB = Path(__file__).resolve().parents[1] / "dev" / "evaluation-2.sqlite"
CST = timezone(timedelta(hours=8))


def peak(at: datetime) -> bool:
    hour = at.astimezone(CST).hour
    return at.weekday() < 5 and (9 <= hour < 12 or 14 <= hour < 18)


def price(
    model: str,
    n: int,
    out: int,
    hit: int = 0,
    writes: int | None = None,
    *,
    busy: bool = True,
) -> int:
    miss = n - hit
    if not 0 <= hit <= n or out < 0 or writes is not None and not 0 <= writes <= miss:
        raise ValueError("Bad usage")
    if model == FLASH:
        return (1000 * miss + 20 * hit + 4000 * out) * (2 if busy else 1)
    if model != LUNA or n > 272000:
        raise ValueError("Outside approved pricing")
    return 100 * miss + 25 * (miss if writes is None else writes) + 10 * hit + 500 * out


def connect() -> sqlite3.Connection:
    DB.parent.mkdir(exist_ok=True)
    db = sqlite3.connect(DB, timeout=30)
    db.execute(
        "create table if not exists charges(run,model,kind,stamp,reserved,amount,usage)"
    )
    db.execute("create table if not exists results(run primary key,payload)")
    return db


def reserve(run: str, model: str, kind: str, size: int, limit: int) -> int:
    ceiling = price(model, size + 4096, limit)
    with closing(connect()) as db, db:
        db.execute("begin immediate")
        used = db.execute(
            "select coalesce(sum(amount),0) from charges where model=?", (model,)
        ).fetchone()[0]
        if ceiling + used > CAP[model]:
            raise RuntimeError("Budget exhausted")
        key = db.execute(
            "insert into charges values(?,?,?,?,?,?,null)",
            (run, model, kind, datetime.now(CST).isoformat(), ceiling, ceiling),
        ).lastrowid
        assert key
        return key


def settle(key: int, usage: dict) -> int:
    with closing(connect()) as db, db:
        db.execute("begin immediate")
        model, start, ceiling = db.execute(
            "select model,stamp,reserved from charges where rowid=? and usage is null",
            (key,),
        ).fetchone()
        details = usage.get("prompt_tokens_details") or {}
        hit = usage.get("prompt_cache_hit_tokens", details.get("cached_tokens")) or 0
        now = datetime.now(CST)
        before = datetime.fromisoformat(start)
        actual = price(
            model,
            usage["prompt_tokens"],
            usage["completion_tokens"],
            hit,
            details.get("cache_write_tokens"),
            busy=peak(before) or peak(now) or before.hour != now.hour,
        )
        if actual > ceiling:
            raise RuntimeError("Usage outside reservation")
        db.execute(
            "update charges set amount=?,usage=? where rowid=?",
            (actual, json.dumps(usage), key),
        )
        return actual


__all__ = ["reserve", "settle", "connect", "price", "FLASH", "LUNA"]
