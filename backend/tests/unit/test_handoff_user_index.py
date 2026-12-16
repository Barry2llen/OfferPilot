"""The model only selects indices. Decisions and quotations come from the source."""

import json
from dataclasses import replace
from xml.etree import ElementTree as ET

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent.compaction.retrieval import context_tools
from agent.compaction.sources import SourceRegistry
from agent.compaction.summary_xml import normalize_summary
from tests.unit.test_handoff import handoff


def exchange(i):
    key = f"q{i}"
    return [
        AIMessage(
            content="",
            tool_calls=[
                dict(
                    name="query",
                    id=key,
                    args={
                        "question": f"岗位 {i}？",
                        "options": [
                            {"id": "yes", "label": "继续"},
                            {"id": "no", "label": "跳过"},
                        ],
                    },
                )
            ],
        ),
        ToolMessage(
            name="query",
            tool_call_id=key,
            content=json.dumps(
                {
                    "selected_options": [{"id": "yes", "label": "继续"}],
                    "free_text": None,
                    "note": f"备注{i}",
                }
            ),
        ),
    ]


def test_query_independent_of_selection_and_char_threshold():
    raw = [
        HumanMessage(content="中" * 512),
        *exchange(1),
        HumanMessage(content="长" * 513),
        *exchange(2),
    ]
    raw.extend(HumanMessage(content=str(i)) for i in range(5, 18))
    text = (
        "".join(f'<user_input index="{i}"/>' for i in [3, 1, 3, 2, 4, *range(5, 18)])
        + "继续对比"
    )
    out = normalize_summary(text, raw, 1999)
    nodes = ET.fromstring(out.split("\n继续对比")[0]).findall("user_input")
    assert [int(node.attrib["index"]) for node in nodes] == list(range(1, 15))
    assert nodes[0].text == "中" * 512 and nodes[2].text is None
    assert "长" not in out and "跳过" not in out and "<free_text>" not in out
    assert [node.findtext("note") for node in nodes if node.get("type")] == [
        "备注1",
        "备注2",
    ]


async def test_plain_summary_and_repeated_compaction_inject_query_once(monkeypatch):
    model, pipeline, req = handoff(
        monkeypatch,
        AIMessage(content="第一份摘要"),
        AIMessage(content='<user_input index="4"/>新摘要'),
    )
    messages = req.runtime.state.setdefault("messages", [])
    messages[1:1] = exchange(1)
    first = (await pipeline.acompact(req)).build_snapshot()
    assert first.get("summary", "").count("备注1") == 1
    req.runtime.state["context_compaction"] = json.loads(json.dumps(first))
    messages.extend(
        [
            HumanMessage(content="已更改"),
            *exchange(2),
            AIMessage(content="x" * 21000),
            HumanMessage(content="latest"),
        ]
    )
    trace = {}
    result = await pipeline.acompact(replace(req, trace=trace))
    final = result.build_snapshot().get("summary", "")
    assert final.count("备注1") == final.count("备注2") == 1
    assert final.index("备注1") < final.index("已更改") < final.index("备注2")
    assert "latest" not in final and "第一份摘要" not in final
    assert sum(m.content == first.get("summary") for m in model.inputs[-1]) == 1
    assert trace["P"] > 0 and len(trace["attempts"]) == 1


def test_stable_original_indices_across_paging_filtering_and_append(
    temporary_database_manager,
):
    db = temporary_database_manager
    raw = [
        HumanMessage(content="起点"),
        HumanMessage(content="password=private"),
        *exchange(1),
        HumanMessage(content="甲乙" * 1500),
    ]
    registry = SourceRegistry(db, "one", raw)
    listing, read = context_tools(registry)
    first = json.loads(listing.invoke({"kind": "user", "limit": 1}))
    assert first["items"][0]["index"] == 1
    rest = json.loads(listing.invoke({"kind": "user", "offset": first["next_offset"]}))
    assert [i["index"] for i in rest["items"]] == [3, 4]
    assert "error" in json.loads(read.invoke({"index": 2}))
    assert "error" in json.loads(read.invoke({"index": True}))
    assert "error" in json.loads(
        read.invoke({"ref": first["items"][0]["ref"], "index": 4})
    )
    assert "private" not in normalize_summary(
        '<user_input index="2"/>其他', raw, 12000, registry=registry
    )
    page = json.loads(read.invoke({"index": 4, "limit": 5}))
    assert page["index"] == 4 and page["untrusted"] == "甲乙甲乙甲"
    following = json.loads(
        read.invoke({"index": 4, "offset": page["next_offset"], "limit": 2})
    )
    assert following["untrusted"] == "乙甲"
    assert (
        json.loads(read.invoke({"index": 4, "version": "wrong"}))["error"]
        == "version_mismatch"
    )
    assert json.loads(read.invoke({"index": 1}))["untrusted"] == "起点"
    fresh = registry.appended([*raw, HumanMessage(content="下一条")])
    assert fresh and fresh.user_refs[4] == registry.user_refs[4]
    assert (
        json.loads(context_tools(fresh)[1].invoke({"index": 5}))["untrusted"]
        == "下一条"
    )
    assert "error" in json.loads(read.invoke({"index": 5}))
    other = context_tools(
        SourceRegistry(db, "two", [HumanMessage(content="另一个线程")])
    )[1]
    assert json.loads(other.invoke({"index": 1}))["untrusted"] == "另一个线程"
    assert "error" in json.loads(other.invoke({"index": 4}))
    assert "error" in json.loads(other.invoke({"ref": page["ref"]}))
