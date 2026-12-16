"""Paid Supervisor and manual compaction checks with simulated reservations."""

import json
import os

import httpx
import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from openai import AsyncOpenAI

from agent.agents.supervisor.agent import SupervisorAgent
from agent.compaction import DatabaseCompactionModelResolver
from main import create_app
from tests.round2_eval import LUNA, Meter
from tests.unit.test_context_compaction_integration import (
    _read_selected_model,
    _save_capacity_models,
)
from tests.unit.test_context_retrieval import app_config


@pytest.mark.parametrize("case", ["manual", "tools", "control"])
async def test_live(case, temporary_app_config, monkeypatch):
    if not os.getenv("V4LIVE"):
        pytest.skip("Paid evaluation disabled")
    config = app_config(temporary_app_config)
    app = create_app(config)
    meter = Meter({})
    meter.run = "graph-" + case + "-v4" + os.environ["V4LIVE"]
    meter.model = meter.summary = LUNA
    operations = []

    @tool
    def reserve(room: str) -> str:
        """模拟预订指定的房间。每个房间只允许调用一次。"""
        operations.append(room)
        return (
            "ticket "
            + {"A": "Q77", "B": "R83"}[room]
            + " confirmed. "
            + "receipt " * 900
        )

    async def live(messages, tools, kind, limit):
        async with AsyncOpenAI(
            api_key=dotenv_values(".env.test", interpolate=False)["OPENAI_API_KEY"],
            base_url="https://api.openai.com/v1",
            max_retries=0,
            http_client=httpx.AsyncClient(
                trust_env=False, follow_redirects=False, timeout=60
            ),
        ) as api:
            meter.clients[LUNA] = api
            return await meter.generate(messages, tools, kind, limit)

    class Main:
        def bind_tools(self, tools):
            self.tools = tools
            return self

        async def ainvoke(self, messages):
            for m in messages:
                if "current_turn_progress" in str(m.content):
                    print("PROGRESS", m.content)
            r = await live(messages, self.tools, "main", 2000)
            return AIMessage(
                content=r.content or "",
                tool_calls=[
                    dict(
                        name=c.function.name,
                        id=c.id,
                        args=json.loads(c.function.arguments),
                    )
                    for c in r.tool_calls or []
                ],
            )

    class Summary:
        async def ainvoke(self, messages, **kwargs):
            assert case == "manual" and "最后改为成都" in str(messages)
            r = await live(messages, [], "summary", 1500)
            return AIMessage(content=r.content or "")

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: Summary()
    )
    monkeypatch.setattr(
        "agent.graphs.model_call.load_chat_model", lambda *a, **k: Main()
    )
    with TestClient(app) as client:
        main, _ = _save_capacity_models(
            client, 4500 if case == "tools" else 48000, 65000
        )
        model = _read_selected_model(app.state.database, main)
        run: RunnableConfig = {
            "configurable": {"thread_id": case},
            "recursion_limit": 16,
        }
        graph = SupervisorAgent(
            config=config,
            checkpointer=app.state.checkpointer,
            context_database=app.state.database,
            tools=[reserve],
            compaction_model_resolver=DatabaseCompactionModelResolver(
                app.state.database
            ),
        ).get_agent()
        prompt = (
            "背景" * 1000
            + "请调用 reserve 分别预订 A 和 B 两个厅，各一次，不得重复。返回两个票号。"
        )
        if case == "manual":
            graph.update_state(
                run,
                {
                    "messages": [
                        HumanMessage(content="投上海，最低月薪20k，禁止投递。"),
                        AIMessage(content="背景资料。" * 950),
                        HumanMessage(content="最后改为成都，最低月薪25k，其余不变。"),
                    ]
                },
                as_node="model_call",
            )
            url = "/ai/chats/manual"
            history = client.get(url + "/history").json()
            response = client.post(url + "/compact", json={"selection_id": main})
            print("MANUAL", response.status_code, response.text[:300])
            assert response.status_code == 200
            assert (
                response.json()["changed"]
                and history["messages"]
                == client.get(url + "/history").json()["messages"]
            )
            prompt = "只回复当前城市、最低月薪（k为单位）、是否允许投递。"
        result = await graph.ainvoke(
            {"messages": [HumanMessage(content=prompt)], "model": model},
            run,
            durability="sync",
        )
        answer = result["messages"][-1].content
        print("RESULT", case, operations, answer)
        if case == "manual":
            assert "成都" in answer and "25" in answer and not operations
            assert any(
                term in answer for term in ("不允许", "禁止", "不可", "不准", "否")
            )
        else:
            assert (
                sorted(operations) == ["A", "B"] and "Q77" in answer and "R83" in answer
            )
