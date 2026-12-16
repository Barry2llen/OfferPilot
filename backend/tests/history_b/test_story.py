"""Offline checks for the chronology and material placement in history B."""

from tests.history_b.story import build


def _source(index: int) -> dict:
    return {
        "company": f"虚构公司{index}科技",
        "role": "Python 后端开发",
        "domain": "票务预约",
        "topic": "请求重试",
        "code": f"GR-{index}",
        "article": f"工程文章标题 {index}\n原始工程正文-{index}-结束",
        "job": f"岗位标题 {index}\n原始岗位正文-{index}-结束",
        "interview": f"面经标题 {index}\n原始面经正文-{index}-结束",
        "exercise": f"训练题标题 {index}\n原始训练题正文-{index}-结束"
        if index % 3 == 0
        else "",
    }


def _visible_texts(event: dict) -> list[str]:
    texts = [event["user"], event["answer"]]
    texts.extend(file["text"] for file in event.get("files", []))
    texts.extend(
        result["text"] for result in event.get("search", {}).get("results", [])
    )
    return texts


def test_materials_appear_once_and_direct_jd_is_in_user_message() -> None:
    sources = [_source(index) for index in range(24)]
    events = build(sources)
    texts = [text for event in events for text in _visible_texts(event)]

    for source in sources:
        for key in ("article", "job", "interview", "exercise"):
            if body := source[key]:
                assert sum(text.count(body) for text in texts) == 1
    for event in events:
        if "jd" in event:
            assert event["jd"] in event["user"]
        assert event["user"] and event["answer"]
        assert {"stage", "round_index", "keys"} <= event["_facts"].keys()


def test_milestones_preserve_corrections_and_resume_versions() -> None:
    events = build([_source(index) for index in range(30)])
    first_by_stage = {
        event["_facts"]["stage"]: event
        for event in events
        if event["_facts"]["stage"] >= 0 and event["_facts"]["round_index"] == 0
    }
    assert first_by_stage[0]["_facts"]["primary_track"] == "订单服务后端"
    assert first_by_stage[1]["_facts"]["primary_track"] == "知识库助手"
    assert first_by_stage[2]["_facts"]["job_search_status"] == "paused"
    resumed = next(
        event
        for event in events
        if event["_facts"]["stage"] == 2 and event["_facts"]["round_index"] == 1
    )
    assert resumed["_facts"]["job_search_status"] == "active"
    assert first_by_stage[3]["_facts"]["resume_claim_status"] == "withdrawn"
    assert first_by_stage[4]["_facts"]["resume_claim_status"] == "narrow_claim_restored"
    assert first_by_stage[4]["_facts"]["primary_track"] == "订单服务后端"
    versions = [
        file["text"]
        for event in events
        for file in event.get("files", [])
        if file["name"] == "林遥_求职简历.md"
    ]
    assert len(versions) == len(set(versions)) == 3


def test_long_history_has_bounded_rounds_and_preference_changes() -> None:
    events = build([_source(index) for index in range(210)])
    assert len(events) == 240
    assert any("decision" in event for event in events[:5])
    assert any("jd" in event for event in events[:7])
    assert any("search" in event for event in events[:7])
    updates = events[-1]["_facts"]["preference_updates"]
    assert len(updates) == 12
    practice = [
        update["value"] for update in updates if update["key"] == "practice_mode"
    ]
    assert len(set(practice)) == 2
    assert events[-1]["_facts"]["real_jd_analysis_count"] == sum(
        "jd" in event for event in events
    )
