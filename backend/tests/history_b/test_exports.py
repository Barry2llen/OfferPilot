"""No live provider or workspace data required."""

import json
from pathlib import Path

import pytest
from langchain_core.messages import (
    AIMessage,
    HumanMessage,
    ToolMessage,
    message_to_dict,
)

from tests.history_b import cuts
from tests.history_b.assemble import split_pages


def test_job_and_interview_are_separate():
    job = "招聘细则\n" + "应聘条件及面试流程。" * 20
    interview = "我在雨舟科技面试的经历\n" + "给面试官讲了项目的取舍。" * 24
    for sep, end in [("\n---NEXT---\n", ""), ("\n\n", "\n---NEXT---"), ("\n---\n", "")]:
        assert split_pages(job + sep + interview + end, "雨舟科技") == (job, interview)
    with pytest.raises(ValueError):
        split_pages(job, "雨舟科技")


def test_complete_turn_export_without_vocab_network(tmp_path: Path, monkeypatch):
    class Codec:
        def encode_ordinary(self, value: str):
            return list(value)

    monkeypatch.setattr(cuts.tiktoken, "get_encoding", lambda _: Codec())
    user = HumanMessage(content="只读原始资料。")
    action = AIMessage(
        content="",
        tool_calls=[{"id": "c1", "name": "web_search", "args": {"query": "offer"}}],
    )
    result = ToolMessage(
        content="职位原文", artifact={"hidden": "x" * 1000}, tool_call_id="c1"
    )
    answer = AIMessage(content="请确认岗位。")
    with pytest.raises(ValueError, match="Unfinished"):
        cuts.boundaries([user, action, result])
    history = [
        user,
        action,
        result,
        answer,
        HumanMessage(content="稍后再看"),
        AIMessage(content="好"),
    ]
    ends = cuts.boundaries(history)
    assert [n for n, _ in ends] == [4, 6] and ends[-1][1] < 1000
    path = tmp_path / "input.jsonl"
    path.write_text(
        "".join(json.dumps(message_to_dict(m)) + "\n" for m in history), encoding="utf8"
    )
    monkeypatch.setattr(cuts, "TARGETS", (ends[0][1],))
    [cut] = cuts.export(path, tmp_path / "out")
    assert cut["turn"] == 1 and cut["messages"] == 4
    assert (
        len((tmp_path / "out" / "0k" / "messages.jsonl").read_bytes().splitlines()) == 4
    )
