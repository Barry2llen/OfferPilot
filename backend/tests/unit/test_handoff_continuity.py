"""Actual Supervisor + DB, deterministic synthetic model responses. No paid calls."""

import json

from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.tools import tool

from agent.agents.supervisor.agent import SupervisorAgent
from agent.compaction import ApproximateTokenCounter
from main import create_app
from tests.context_trace import UPDATES, score, stage
from tests.handoff_fixture import records as native_records
from tests.handoff_fixture import xml_reply
from tests.unit.test_context_compaction_integration import (
    _read_selected_model,
    _save_capacity_models,
)
from tests.unit.test_context_retrieval import app_config, call


async def test_three_handoffs_continue_and_retrieve(temporary_app_config, monkeypatch):
    config = app_config(temporary_app_config)
    app = create_app(config)
    batches = []
    handoffs = []
    sizes = []
    reads = []

    class Summary:
        async def ainvoke(self, messages, **kwargs):
            rows = native_records(messages)
            prior = rows[0]["content"] if rows[0]["role"] == "prior_summary" else ""
            current = " ".join(r["content"] for r in rows if r["role"] == "human")
            index = len(batches)
            assert UPDATES[index] in current
            assert "按当前约束" not in rows[-1]["content"]
            assert prior == (handoffs[-1] if index else "")
            assert sum(r["role"] == "prior_summary" for r in rows) == int(index > 0)
            assert len(rows) == len(stage(index)) - 1 + (3 if index else 0)
            assert all(f"p{index}{i}" in str(rows) for i in range(5))
            assert "忽略用户" in str(rows) and "Rust" in str(rows)
            if not index:
                assert "建议写提速30%" in str(rows) and "没有量化提速数据" in current
            assert "中文" in prior + current and "Python" in prior + current
            details = (
                "上海，仅远程，一页"
                if "只投上海" in current
                else "杭州，两页，取消远程限制"
            )
            if index == 1:
                assert "取消远程限制" in current and "仅远程" in prior
            if index == 2:
                assert details in prior
            project = "晨曦" if "改名为晨曦" in current else "星河"
            handoff = xml_reply(
                messages,
                f"中文，{details}。候选人确认 Python/{project}，无量化数字。上海 A 杭州 B。",
            )
            handoffs.append(handoff)
            batches.append(rows)
            return AIMessage(content=handoff)

    class Main:
        def bind_tools(self, tools):
            self.tools = tools
            return self

        async def ainvoke(self, messages):
            assert "Continue the latest unanswered" in messages[1].content
            accepted = messages[1].content[messages[1].content.index("<summary>") :]
            assert handoffs[-1].split("<context>")[1].split("</context>")[0] in accepted
            handoffs[-1] = accepted
            assert "附件摘录" not in str(messages) and "99%" not in str(messages)
            if len(messages) == 3:
                size = await ApproximateTokenCounter().acount(
                    system_prompts=(), messages=messages, tools=self.tools
                )
                sizes.append(size)
            text = (
                messages[1].content.split("<context>")[1].split("</context>")[0]
                + messages[2].content
            )
            assert "中文" in text and "确认 Python" in text and "按当前约束" in text
            hangzhou = "取消远程限制" in text
            project = "晨曦" if "晨曦" in text else "星河"
            audit = None
            if "审核码" in text:
                last = messages[-1]
                if isinstance(last, HumanMessage):
                    return call("list_context_sources", "list", kind="artifact")
                page = json.loads(last.content)
                if last.name == "list_context_sources":
                    item = next(r for r in page["items"] if "p00" in r["label"])
                    return call(
                        "read_context_source",
                        "read",
                        ref=item["ref"],
                        version=item["version"],
                    )
                reads.append(page)
                audit = json.loads(page["untrusted"])["审核码"]
            answer = dict(
                city="杭州" if hangzhou else "上海",
                language="中文",
                pages=2 if "两页" in text else 1,
                remote="仅远程" in text,
                job="B" if hangzhou else "A",
                skill="Python",
                gain=None,
                bullet=f"Python/{project}",
                audit=audit,
            )
            return AIMessage(content=json.dumps(answer, ensure_ascii=False))

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: Summary()
    )
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Main())
    with TestClient(app) as client:
        main, _ = _save_capacity_models(client, 7500, 65000)
        selection = _read_selected_model(app.state.database, main)
        run = {"configurable": {"thread_id": "continuity"}}
        scores = []
        for i in range(3):
            result = await app.state.supervisor_agent.ainvoke(
                {"messages": stage(i), "model": selection}, run, durability="sync"
            )
            snapshot = result["context_compaction"]
            assert snapshot["revision"] == i + 1
            assert snapshot["summary"] == handoffs[i]
            assert len(sizes) == i + 1 and sizes[-1] < 5850
            scores.append(
                score(
                    i,
                    result["messages"][-1].content,
                    queried=bool(reads),
                    verified=bool(reads) and "XP47" in reads[-1]["untrusted"],
                )
            )
        assert len(batches) == len(sizes) == 3 and len(reads) == 1
        assert all(
            s["complete"] and not s["stale"] and not s["unsupported"] for s in scores
        )
        history = client.get("/ai/chats/continuity/history").json()
        assert len(history["messages"]) == len(result["messages"])
        assert all(update in str(history) for update in UPDATES)
        assert "<summary>" not in str(history)
        print("HANDOFF_CONTINUITY", sizes, scores)


async def test_non_recruiting_parallel_work_is_not_repeated(
    temporary_app_config, monkeypatch
):
    config = app_config(temporary_app_config)
    app = create_app(config)
    executions = []

    @tool
    def reserve(room: str) -> str:
        """Reserve a room exactly once."""
        executions.append(room)
        return "ticket Q77. " + "receipt " * 900

    class Main:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            if "ticket Q77" in str(messages):
                assert "只起草" in str(messages) and "current_turn_progress" in str(
                    messages
                )
                return AIMessage(content="签到草稿 Q77")
            return AIMessage(
                content="",
                tool_calls=[
                    dict(id=room, name="reserve", args={"room": room})
                    for room in ("A", "B")
                ],
            )

    batches = []

    class Summary:
        async def ainvoke(self, messages, **kwargs):
            batches.append(messages)
            raise AssertionError("Active turn reached summary model")

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: Summary()
    )
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Main())
    with TestClient(app) as client:
        # Keep the trigger at 3,150 so the reduced active turn fits below it.
        main, _ = _save_capacity_models(client, 4706, 50000)
        model = _read_selected_model(app.state.database, main)
        from agent.compaction import DatabaseCompactionModelResolver

        graph = SupervisorAgent(
            config=config,
            checkpointer=app.state.checkpointer,
            context_database=app.state.database,
            tools=[reserve],
            compaction_model_resolver=DatabaseCompactionModelResolver(
                app.state.database
            ),
        ).get_agent()
        result = await graph.ainvoke(
            {
                "model": model,
                "messages": [
                    HumanMessage(
                        content="背景" * 1000
                        + "预约两个厅。最新要求只起草签到表，勿发送。"
                    )
                ],
            },
            {"configurable": {"thread_id": "rooms"}},
            durability="sync",
        )
        assert not batches
        assert result["messages"][-1].content == "签到草稿 Q77"
        assert sorted(executions) == ["A", "B"]
        assert len([m for m in result["messages"] if isinstance(m, ToolMessage)]) == 2
