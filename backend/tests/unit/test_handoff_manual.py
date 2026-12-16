import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage

from main import create_app
from tests.handoff_fixture import xml_reply
from tests.unit.test_context_compaction_integration import _save_capacity_models
from tests.unit.test_handoff import Replies


def test_manual_routes_are_isolated_and_retryable(temporary_app_config, monkeypatch):
    app = create_app(temporary_app_config)
    text = "请整理未完成的工作。" * 300
    model = Replies("", " ", "交接信息")
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: model
    )
    monkeypatch.setattr(
        "agent.graphs.model_call.load_chat_model",
        lambda *a, **k: pytest.fail("manual compaction cannot call main"),
    )
    with TestClient(app) as client:
        main, _ = _save_capacity_models(client, 48000, 80000)
        body = {"selection_id": main}
        url = "/ai/chats/manual"
        assert client.post(url + "/compact", json=body).status_code == 404
        assert client.post(url + "/compact", json={}).status_code == 422
        graph = app.state.supervisor_agent
        config = {"configurable": {"thread_id": "manual"}}
        graph.update_state(
            config,
            {"messages": [HumanMessage(content=text), AIMessage(content="已完成 A")]},
            as_node="model_call",
        )
        history = client.get(url + "/history").json()
        before = graph.get_state(config)
        estimate = client.post(url + "/context", json=body).json()
        assert not estimate["changed"] and not model.inputs
        failed = client.post(url + "/compact", json=body)
        assert failed.status_code == 503 and "摘要" in failed.json()["detail"]
        assert graph.get_state(config).config == before.config
        success = client.post(url + "/compact", json=body)
        assert success.status_code == 200, success.text
        result = success.json()
        assert result["changed"] and result["revision"] == 1
        assert (
            estimate["before_tokens"]
            == result["before_tokens"]
            > result["after_tokens"]
        )
        assert (
            client.post(url + "/context", json=body).json()["before_tokens"]
            == result["after_tokens"]
        )
        after = graph.get_state(config)
        assert after.values["messages"] == before.values["messages"]
        assert "交接信息" in after.values["context_compaction"]["summary"]
        unchanged = client.post(url + "/compact", json=body).json()
        assert not unchanged["changed"] and unchanged["revision"] == 1
        assert graph.get_state(config).config == after.config
        assert client.get(url + "/history").json()["messages"] == history["messages"]
        assert client.get("/ai/chat/runs?thread_id=manual").json() == []
        paths = client.get("/openapi.json").json()["paths"]
        op = paths["/ai/chats/{thread_id}/compact"]["post"]
        assert "409" in op["responses"] and op["summary"].isascii()


def test_manual_lock_rejects_delete_submit_and_concurrent_request(
    temporary_app_config, monkeypatch
):
    app = create_app(temporary_app_config)
    started = threading.Event()
    release = threading.Event()

    class Delayed:
        async def ainvoke(self, *a, **k):
            started.set()
            await asyncio.to_thread(release.wait, 8)
            return AIMessage(content=xml_reply(a[0], "compressed"))

    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: Delayed()
    )
    with TestClient(app) as client, ThreadPoolExecutor(1) as pool:
        main, _ = _save_capacity_models(client, 48000, 80000)
        body = {"selection_id": main}
        graph = app.state.supervisor_agent
        config = {"configurable": {"thread_id": "manual"}}
        graph.update_state(
            config,
            {"messages": [HumanMessage(content="long " * 1000)]},
            as_node="model_call",
        )
        url = "/ai/chats/manual/compact"
        pending = pool.submit(client.post, url, json=body)
        try:
            assert started.wait(6)
            conflict = client.post(url, json=body, headers={"Accept-Language": "en-US"})
            assert conflict.status_code == 409 and "busy" in conflict.json()["detail"]
            assert client.delete("/ai/chats/manual").status_code == 409
            assert (
                client.post(
                    "/ai/chat/runs",
                    json={**body, "thread_id": "manual", "prompt": "more"},
                ).status_code
                == 409
            )
            # A writer outside the scheduler still cannot be overwritten.
            graph.update_state(
                config,
                {"messages": [HumanMessage(content="branch")]},
                as_node="model_call",
            )
        finally:
            release.set()
        assert pending.result().status_code == 409
        state = graph.get_state(config)
        assert state.values["messages"][
            -1
        ].content == "branch" and not state.values.get("context_compaction")
        assert client.post(url, json=body).json()["revision"] == 1


def test_sse_never_publishes_summary_and_manual_recovers_failed_run(
    temporary_app_config, monkeypatch
):
    app = create_app(temporary_app_config)
    handoffs = Replies(
        RuntimeError("down"),
        "private handoff",
        AIMessage(
            content=xml_reply([], "private next", count=2),
            additional_kwargs={"reasoning_content": "hidden"},
        ),
    )
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **k: handoffs
    )
    calls = []

    class Main:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            calls.append(messages)
            return AIMessage(content="public answer")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Main())
    with TestClient(app) as client:
        main, _ = _save_capacity_models(client, 36500, 80000)
        body = {"selection_id": main, "thread_id": "failed", "prompt": "继续" * 4000}
        graph = app.state.supervisor_agent
        config = {"configurable": {"thread_id": "failed"}}
        graph.update_state(
            config,
            {"messages": [AIMessage(content="old" * 7000)]},
            as_node="model_call",
        )
        body["prompt"] = "继续"
        failure = client.post("/ai/chat", json=body)
        assert failure.status_code >= 400 and not calls
        response = client.post("/ai/chats/failed/compact", json={"selection_id": main})
        assert response.json()["changed"] and not calls
        assert len(client.get("/ai/chat/runs?thread_id=failed").json()) == 1
        graph.update_state(
            config,
            {
                "messages": [
                    HumanMessage(content="again"),
                    AIMessage(content="old" * 7000),
                ]
            },
            as_node="model_call",
        )
        result = client.post("/ai/chat/stream", json=body)
        assert "context_compaction" in result.text and "completed" in result.text
        assert "public answer" in result.text and len(calls) == 1
        history = client.get("/ai/chats/failed/history").text
        assert (
            "private" not in result.text + history
            and "hidden" not in result.text + history
        )
        assert "private next" in str(calls[0])
