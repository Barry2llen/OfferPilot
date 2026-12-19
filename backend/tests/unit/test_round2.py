"""Offline guards for billing, provenance and scoring."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from tests import round2_budget as ledger
from tests.round2_cases import TASKS, grade


def test_price_units_and_ceiling():
    assert ledger.price(ledger.FLASH, 100, 5, 60) == 122400
    assert ledger.price(ledger.FLASH, 100, 5, 60, busy=False) == 61200
    assert ledger.price(ledger.LUNA, 100, 5, 60, 30) == 7850
    assert ledger.price(ledger.LUNA, 100, 5, 60) == 8100
    with pytest.raises(ValueError):
        ledger.price(ledger.LUNA, 272001, 1)
    with pytest.raises(ValueError):
        ledger.price(ledger.LUNA, 200, 1, 180, 30)


def test_independent_atomic_reservations(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "DB", tmp_path / "db")
    ceiling = ledger.price(ledger.FLASH, 5096, 512)
    monkeypatch.setitem(ledger.CAP, ledger.FLASH, ceiling)

    def run(i):
        try:
            return ledger.reserve(str(i), ledger.FLASH, "summary", 1000, 512)
        except RuntimeError:
            return None

    with ThreadPoolExecutor(4) as pool:
        keys = [k for k in pool.map(run, range(8)) if k]
    assert len(keys) == 1
    # No usage, including an interrupted run, keeps the whole reservation.
    assert run(10) is None
    key = ledger.reserve("retry", ledger.LUNA, "followup", 1000, 512)
    cost = ledger.settle(
        key,
        dict(
            prompt_tokens=100,
            completion_tokens=5,
            prompt_tokens_details=dict(cached_tokens=60, cache_write_tokens=30),
        ),
    )
    assert cost == 7850
    with closing(ledger.connect()) as db:
        assert (
            db.execute("select sum(amount) from charges").fetchone()[0]
            == ceiling + cost
        )


def test_guessed_or_wrong_file_cannot_pass():
    answer = json.dumps(TASKS["files"][1][1])

    def read(origin):
        return dict(
            step=1,
            tool="read_context_source",
            origins=[origin],
            page=json.dumps(dict(untrusted=answer)),
        )

    assert not grade("files", 1, answer, [])["complete"]
    assert not grade("files", 1, answer, [read(0), read(3)])["complete"]
    assert grade("files", 1, answer, [read(0), read(1), read(3)])["complete"]
    assert not grade("work", 1, json.dumps(TASKS["work"][1][1]), [])["complete"]


def test_schema_diagnostics_preserve_strict_ground_truth():
    for base in ["plan", "trip"]:
        for i, (_, expected) in enumerate(TASKS[base]):
            assert expected == TASKS[base + "typed"][i][1]
            assert grade(base, i, json.dumps(expected), [])["complete"]
            changed = expected | {"cloud" if base == "plan" else "order": 0}
            assert not grade(base, i, json.dumps(changed), [])["complete"]
