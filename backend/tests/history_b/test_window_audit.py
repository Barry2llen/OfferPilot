"""Offline tests for window history verification."""

import asyncio
import hashlib
import json
from pathlib import Path

import pytest

import tests.history_b.audit as native_audit
from tests.history_b.generate import generate_history
from tests.history_b.window_audit import _check_budget, audit_windows


class _Encoding:
    def encode_ordinary(self, value: str) -> list[int]:
        return list(range(len(value)))


def _save(path: Path, data: object) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_budget_checks_only_complete_estimates() -> None:
    cut = {
        "target": 64000,
        "trigger": 40000,
        "budget": 45000,
        "main_estimate": 41000,
        "summary_estimate": 30000,
        "summary_limit": 12000,
        "input_cap": 41000,
    }
    _check_budget(cut)
    with pytest.raises(ValueError, match="Main estimate"):
        _check_budget({**cut, "main_estimate": 46000})
    with pytest.raises(ValueError, match="Summary estimate"):
        _check_budget({**cut, "summary_limit": 25000})
    with pytest.raises(ValueError, match="input cap"):
        _check_budget({**cut, "input_cap": 39000})
    _check_budget({"target": 64000})


def test_window_audit_checks_native_evidence_and_rejects_leaks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(native_audit, "_local_o200k_encoding", _Encoding)
    root = tmp_path / "windows"
    root.mkdir()
    job = {
        "company": "栖桥科技",
        "city": "杭州",
        "role": "Python 后端开发",
        "base": 15,
        "days": 0,
        "code": "GR-4100",
    }
    jd = "栖桥科技 GR-4100，杭州，税前月薪15–20k，每周远程0天。"
    timeline = {
        "turns": [
            {
                "user": f"核对简历并分析这份招聘页。{jd}",
                "answer": "已记录。",
                "files": [
                    {
                        "name": "林遥_求职简历.md",
                        "text": "版本 v1\n订单创建、取消和库存状态流转。支付回调保证 exactly-once。",
                    }
                ],
                "decision": {
                    "question": "这轮先做什么？",
                    "labels": ["先讲项目", "先列问题"],
                    "selected": 0,
                    "note": "先核对实现。",
                },
                "jd": jd,
                "jd_meta": job,
            },
            {"user": "继续。", "answer": "好的。"},
        ]
    }
    timeline_path = root / "timeline.json"
    _save(timeline_path, timeline)
    manifest = asyncio.run(generate_history(timeline_path, root / "replay"))
    first = manifest["turns"][0]
    state = {
        "resume_version": "v1",
        "decisions": [],
        "primary_track": None,
        "secondary_track": None,
    }
    _save(root / "oracle.json", [{"facts": state}, {"facts": state}])
    folder = root / "sets" / "64k"
    folder.mkdir(parents=True)
    source = (root / "replay" / "messages.jsonl").read_bytes().splitlines()
    data = b"\n".join(source[: first["message_count"]]) + b"\n"
    (folder / "messages.jsonl").write_bytes(data)
    cut = {
        "target": 64000,
        "turn": 1,
        "messages": first["message_count"],
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    _save(root / "sets" / "cuts.json", [cut])
    _save(
        folder / "task.json",
        {"user": "回查这轮先做什么？的选择和备注，以及 GR-4100 原始招聘页。"},
    )
    _save(
        folder / "expected.json",
        {
            "state": state,
            "choice": "先讲项目",
            "note": "先核对实现。",
            "job": job,
            "salary_max_k": 20,
        },
    )

    def check(*, write: bool = False) -> dict:
        return audit_windows(root, write=write, required_targets=(64000,))

    report = check(write=True)
    assert report["valid"], report["windows"][0]["errors"]
    assert (folder / "audit.json").is_file()
    recovery = json.loads((folder / "recovery.json").read_text(encoding="utf-8"))
    assert "先核对实现。" in (folder / "query-history.xml").read_text(encoding="utf8")
    assert recovery["checkpoint_id"] == first["checkpoint_id"]
    assert recovery["decision_evidence"]["resume_version"] == "v1"

    expected_path = folder / "expected.json"
    expected = json.loads(expected_path.read_text(encoding="utf-8"))
    expected["note"] = "错误备注"
    _save(expected_path, expected)
    invalid = check()
    assert not invalid["valid"]
    assert "choice or note" in invalid["windows"][0]["errors"][0]

    _save(expected_path, {**expected, "note": "先核对实现。"})
    leaked = b"\n".join(source) + b"\n"
    (folder / "messages.jsonl").write_bytes(leaked)
    cut["sha256"] = hashlib.sha256(leaked).hexdigest()
    cut["messages"] = len(source)
    _save(root / "sets" / "cuts.json", [cut])
    invalid = check()
    assert not invalid["valid"]
    assert "message count" in invalid["windows"][0]["errors"][0]


def test_calibration_checks_both_estimate_and_measured_inputs():
    from tests.history_b.windows import validate_counts

    row = dict(
        folder="64k",
        target=64000,
        budget=34000,
        trigger=30600,
        main_estimate=30864,
        main_provider=30820,
        summary_estimate=32131,
        summary_provider=32115,
        summary_limit=7712,
    )
    validate_counts(row)
    for change in (
        dict(main_provider=30599),
        dict(main_estimate=34001),
        dict(summary_provider=47000),
        dict(summary_limit=22000),
    ):
        with pytest.raises(ValueError):
            validate_counts({**row, **change})
