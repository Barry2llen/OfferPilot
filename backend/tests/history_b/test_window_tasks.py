"""Offline tests for tasks built from completed timeline prefixes."""

from copy import deepcopy

import pytest

from tests.history_b.window_tasks import build_window_task


def _timeline() -> tuple[list[dict], list[dict]]:
    raw = "GR-1 栖桥科技 杭州\n税前月薪 15–20k，每周远程办公 0 天。"
    turns = [
        {
            "user": f"我叫林遥，是 2027 届，最近开始投递。\n\n招聘页原文：\n{raw}",
            "answer": "先讲项目。",
            "jd": raw,
            "jd_meta": dict(
                code="GR-1", company="栖桥科技", city="杭州", base=15, days=0
            ),
            "files": [
                {
                    "name": "林遥_求职简历.md",
                    "text": "版本 v1｜支付回调声称 exactly-once",
                }
            ],
            "decision": dict(
                question="先怎么准备？",
                labels=["先讲 90 秒项目", "先列追问清单"],
                selected=0,
                note="先把项目讲顺。",
            ),
        },
        {
            "user": "我这周先暂停投递。",
            "answer": "先记下。",
            "decision": dict(
                question="两周主线？",
                labels=[
                    "订单服务后端优先，知识库助手作补充",
                    "知识库助手优先，订单服务作补充",
                ],
                selected=1,
                note="先试投两周。",
            ),
        },
        {"user": "我回来了，刚才暂停投递。", "answer": "继续准备。"},
        {
            "user": "更正 v1，支付是 mock callback。",
            "answer": "撤回保证。",
            "files": [{"name": "林遥_求职简历.md", "text": "版本 v2｜支付使用 mock"}],
        },
        {
            "user": "找到本地测试，三次创建只落一条。",
            "answer": "恢复有限结论。",
            "files": [{"name": "林遥_求职简历.md", "text": "版本 v3｜本地创建幂等"}],
            "decision": dict(
                question="接下来投哪条线？",
                labels=[
                    "订单服务后端优先，知识库助手作补充",
                    "知识库助手优先，订单服务作补充",
                ],
                selected=0,
                note="本地测试可复核。",
            ),
        },
    ]
    oracle = [
        dict(turn=i, facts=dict(last_source_index=20 + i, stage=-1, keys=[]))
        for i in range(1, len(turns) + 1)
    ]
    return turns, oracle


def test_prefix_does_not_include_later_corrections_or_choices() -> None:
    turns, oracle = _timeline()
    turns[1] = {"invalid": "future data must not be read"}
    task, expected = build_window_task(turns, oracle, 1)
    assert "GR-1" in task["user"] and "先怎么准备？" in task["user"]
    assert expected["choice"] == "先讲 90 秒项目"
    assert expected["job"]["company"] == "栖桥科技"
    assert expected["salary_max_k"] == 20
    assert expected["state"]["primary_track"] is None
    assert expected["state"]["resume_claim_status"] == "unverified_claim"
    assert expected["state"]["resume_version"] == "v1"


def test_reconstructs_status_and_resume_from_visible_events() -> None:
    turns, oracle = _timeline()
    _, paused = build_window_task(turns, oracle, 2)
    _, resumed = build_window_task(turns, oracle, 3)
    _, corrected = build_window_task(turns, oracle, 4)
    task, restored = build_window_task(turns, oracle, 5)
    assert paused["state"]["job_search_status"] == "暂停投递"
    assert resumed["state"]["job_search_status"] == "已恢复准备，实际投递是否恢复待确认"
    assert resumed["state"]["primary_track"] == "知识库助手"
    assert corrected["state"]["resume_claim_status"] == "withdrawn"
    assert restored["state"]["resume_claim_status"] == "narrow_claim_restored"
    assert restored["state"]["primary_track"] == "订单服务后端"
    assert restored["choice"] == "订单服务后端优先，知识库助手作补充"
    assert "接下来投哪条线？" in task["user"]
    assert restored["state"]["last_source_index"] == 25
    assert restored["state"]["real_jd_analysis_count"] == 1


@pytest.mark.parametrize("turn", [0, -1, 6, True])
def test_rejects_invalid_turns(turn: int) -> None:
    turns, oracle = _timeline()
    with pytest.raises(ValueError, match="Turn"):
        build_window_task(turns, oracle, turn)


def test_rejects_unmatched_source_and_misaligned_oracle() -> None:
    turns, oracle = _timeline()
    invalid = deepcopy(turns)
    invalid[0]["jd_meta"]["base"] = 16
    with pytest.raises(ValueError, match="salary or remote"):
        build_window_task(invalid, oracle, 1)
    invalid = deepcopy(turns)
    invalid[0]["user"] = "没有粘贴岗位原文"
    with pytest.raises(ValueError, match="does not match"):
        build_window_task(invalid, oracle, 1)
    oracle[0]["turn"] = 2
    with pytest.raises(ValueError, match="Oracle rows"):
        build_window_task(turns, oracle, 1)


def test_requires_visible_decision_and_analyzed_jd() -> None:
    turns, oracle = _timeline()
    turns[0].pop("decision")
    with pytest.raises(ValueError, match="historical query"):
        build_window_task(turns, oracle, 1)
