import json
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)

from agent.tools import get_all_tools
from db.models import ChatFileORM, ChatThreadFileORM
from main import create_app
from schemas.command import BaseCommand
from schemas.config import Config


@pytest.mark.parametrize("cancel", [False, True, "deny"])
def test_shell_stream_history_and_deletion(
    temporary_app_config, monkeypatch, tmp_path, cancel
):
    import sys
    import time

    from services.shell import workspace

    monkeypatch.chdir(tmp_path)
    seen = []
    command = "echo shell-output; exit 7"
    if cancel:
        command = "echo shell-output; echo ready > started; " + (
            "Start-Sleep 60" if sys.platform == "win32" else "sleep 60"
        )
    prompts = []

    class Model:
        def bind_tools(self, tools):
            seen.append([tool.name for tool in tools])
            return self

        async def ainvoke(self, messages):
            prompts.append(str(messages[0].content))
            if len(seen) == 1:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "shell-1",
                            "name": "shell",
                            "args": {"command": command, "reason": "输出测试内容"},
                        }
                    ],
                )
            return AIMessage(content="done")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(create_app(temporary_app_config)) as client:
        selection = _create_model_selection(client)
        body = {"selection_id": selection, "prompt": "run", "thread_id": "thread-shell"}
        rid = client.post("/ai/chat/runs", json=body).json()["run_id"]
        deadline = time.monotonic() + 15
        while not (
            cards := client.get(f"/ai/chat/runs/{rid}").json()["pending_inputs"]
        ):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        card = cards[0]
        assert card["parameters"]["cwd"] == str(workspace("thread-shell"))
        assert (
            card["parameters"]["timeout"] == 30
            and card["parameters"]["command"] == command
        )
        assert not workspace("thread-shell").exists()
        url = f"/ai/chat/runs/{rid}/inputs/{card['request_id']}"
        approval = {"type": "permission", "decision": "approve"}
        assert (
            client.post(
                url, json={"answer": {**approval, "command": "echo changed"}}
            ).status_code
            == 422
        )
        if cancel == "deny":
            assert (
                client.post(
                    url, json={"answer": {**approval, "decision": "deny"}}
                ).status_code
                == 200
            )
            stream = client.get(f"/ai/chat/runs/{rid}/events?after=1").text
            assert "user_denied" in stream and "event: tool_start" not in stream
            assert not workspace("thread-shell").exists()
            assert "user_denied" in client.get("/ai/chats/thread-shell/history").text
            return
        assert client.post(url, json={"answer": approval}).status_code == 200
        if cancel:
            while not (workspace("thread-shell") / "started").exists():
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert (
                client.post(f"/ai/chat/runs/{rid}/cancel").json()["status"]
                == "cancelled"
            )
            response = client.get(f"/ai/chat/runs/{rid}/events")
        else:
            response = client.get(f"/ai/chat/runs/{rid}/events?after=1")
        assert response.status_code == 200
        assert "shell" in seen[0]
        if cancel:
            snapshot = json.loads(response.text.split("data: ", 1)[1])
            failures = [
                event["data"]
                for event in snapshot["events"]
                if event["event"] == "tool_error"
            ]
            assert len(failures) == 1
            assert failures[0]["output"]["error"] == "cancelled"
        else:
            assert "event: tool_error" in response.text
        assert str(workspace("thread-shell")) in prompts[0]
        assert ("event: final" in response.text) == (not cancel)
        history = client.get("/ai/chats/thread-shell/history").json()
        output = next(m["content"] for m in history["messages"] if m["role"] == "tool")
        assert output["command"] == command
        if cancel:
            assert output["error"] == "cancelled"
        else:
            assert output["exit_code"] == 7
        assert output["stdout"].strip() == "shell-output"
        assert workspace("thread-shell").is_dir()
        assert client.delete("/ai/chats/thread-shell").status_code == 204
        assert not workspace("thread-shell").exists()


def test_history_pagination_only_materializes_requested_page(
    temporary_app_config, monkeypatch
):
    from services.chat_history_service import ChatHistoryService

    app = create_app(temporary_app_config)
    loaded = []
    original = ChatHistoryService._get_checkpoint_state

    def capture(self, thread_id):
        loaded.append(thread_id)
        return original(self, thread_id)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        for index in range(8):
            checkpoint = _message_checkpoint(
                f"{index:032d}.0000000000000001",
                [HumanMessage(content=str(index)), AIMessage(content="done")],
            )
            checkpointer.put(
                {"configurable": {"thread_id": f"page-{index}"}},
                checkpoint,
                {"source": "loop", "step": 0, "parents": {}},
                checkpoint["channel_versions"],
            )
        monkeypatch.setattr(ChatHistoryService, "_get_checkpoint_state", capture)
        response = client.get("/ai/chats?limit=2&offset=5")
        assert response.status_code == 200
        assert len(response.json()["items"]) == 2
        assert len(loaded) == 2


def _payload_text(response):
    """Compare established event payloads separately from new transport metadata."""
    output = []
    event_name = ""
    for line in response.text.splitlines():
        if line.startswith("event: "):
            event_name = line[7:]
        if line.startswith("data: "):
            data = json.loads(line[6:])
            for key in ("run_id", "event_id", "tool_call_id"):
                data.pop(key, None)
            if event_name == "thread":
                data = {
                    key: data[key]
                    for key in (
                        "thread_id",
                        "resolved_attachments",
                        "attachment_count",
                        "requires_image_input",
                    )
                }
            elif event_name == "tool_start":
                data = {key: data[key] for key in ("thread_id", "tool_name", "input")}
            line = "data: " + json.dumps(data, ensure_ascii=False)
        output.append(line)
    return "\n".join(output)


def _install_agent(client, fake):
    from types import SimpleNamespace

    class RunAgentAdapter:
        async def aget_state(self, *args, **kwargs):
            return SimpleNamespace(values={}, tasks=(), next=())

        async def aupdate_state(self, *args, **kwargs):
            pass

        async def astream_events(self, state, config, **kwargs):
            if not hasattr(fake, "astream_events") or (
                hasattr(fake, "ainvoke")
                and not __import__(
                    "agent.interactions", fromlist=["interaction_context"]
                )
                .interaction_context.get()
                .interactive
            ):
                result = await fake.ainvoke(state, config)
                yield {"event": "on_chain_end", "data": {"output": result}}
                return
            async for event in fake.astream_events(state, config, **kwargs):
                kind = event.get("event")
                if kind in {"on_tool_start", "on_tool_end", "on_tool_error"}:
                    data = {
                        **event.get("data", {}),
                        "tool_name": event.get("name"),
                        "tool_call_id": "test-" + event.get("name", "tool"),
                    }
                    name = {
                        "on_tool_start": "on_app_tool_start",
                        "on_tool_end": "on_app_tool_end",
                        "on_tool_error": "on_tool_call_error",
                    }[kind]
                    yield {"event": "on_custom_event", "name": name, "data": data}
                else:
                    yield event

    cast(FastAPI, client.app).state.chat_runs.agent = RunAgentAdapter()


def _create_model_selection(
    client: TestClient,
    *,
    provider_name: str = "default-openai",
    model_name: str = "gpt-4o-mini",
    supports_image_input: bool = False,
) -> int:
    provider = client.post(
        "/model-providers",
        json={
            "provider": "OpenAI",
            "name": provider_name,
        },
    )
    selection = client.post(
        "/model-selections",
        json={
            "provider_name": provider_name,
            "model_name": model_name,
            "supports_image_input": supports_image_input,
        },
    )

    assert provider.status_code == 200
    assert selection.status_code == 200
    return selection.json()["id"]


def _checkpoint(checkpoint_id: str, message: str) -> dict:
    version = f"00000000000000000000000000000001.{uuid4().hex[:16]}"
    return {
        "v": 2,
        "id": checkpoint_id,
        "ts": "2026-04-25T00:00:00+00:00",
        "channel_values": {"messages": [message]},
        "channel_versions": {"messages": version},
        "versions_seen": {"model": {"messages": version}},
        "updated_channels": ["messages"],
        "pending_sends": [],
    }


def _message_checkpoint(checkpoint_id: str, messages: list[object]) -> dict:
    version = f"{checkpoint_id.split('.')[0]}.{uuid4().hex[:16]}"
    return {
        "v": 2,
        "id": checkpoint_id,
        "ts": "2026-04-25T00:00:00+00:00",
        "channel_values": {"messages": messages},
        "channel_versions": {"messages": version},
        "versions_seen": {"model": {"messages": version}},
        "updated_channels": ["messages"],
        "pending_sends": [],
    }


def test_ai_chat_endpoint_invokes_supervisor_and_persists_checkpoint(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        seen: list[tuple[dict, dict]] = []

        class FakeSupervisorAgent:
            async def ainvoke(self, state: dict, config: dict) -> dict:
                seen.append((state, config))
                checkpoint = _checkpoint(
                    "00000000000000000000000000000001.0000000000000001",
                    "checkpointed",
                )
                checkpointer.put(
                    config,
                    checkpoint,
                    {"source": "input", "step": -1, "run_id": "run-ai", "parents": {}},
                    checkpoint["channel_versions"],
                )
                return {"messages": [AIMessage(content="AI response")]}

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat",
            json={
                "selection_id": selection_id,
                "prompt": "  hello\n`x = 'a&b'`  ",
                "thread_id": "thread-ai",
            },
        )
        saved = checkpointer.get_tuple({"configurable": {"thread_id": "thread-ai"}})

    assert response.status_code == 200
    assert response.json() == {
        "thread_id": "thread-ai",
        "content": "AI response",
    }
    assert seen[0][0]["model"].id == selection_id
    assert seen[0][0]["messages"][0].content == "  hello\n`x = 'a&b'`  "
    assert seen[0][1] == {
        "configurable": {"thread_id": "thread-ai"},
        "recursion_limit": 100,
    }
    assert saved is not None
    assert saved.checkpoint["channel_values"]["messages"] == ["checkpointed"]


def test_ai_chat_endpoint_generates_thread_id_when_missing(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def ainvoke(self, state: dict, config: dict) -> dict:
                assert config["configurable"]["thread_id"]
                return {"messages": [AIMessage(content="generated thread")]}

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
            },
        )

    assert response.status_code == 200
    thread_id = response.json()["thread_id"]
    assert len(thread_id) == 6
    assert set(thread_id) <= set("0123456789abcdefghjkmnpqrstvwxyz")
    assert response.json()["content"] == "generated thread"


def test_ai_chat_endpoint_uses_configured_graph_recursion_limit(
    temporary_app_config: Config,
) -> None:
    config = temporary_app_config.model_copy(update={"graph_recursion_limit": 250})
    app = create_app(config)
    seen_configs: list[dict] = []

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def ainvoke(self, state: dict, config: dict) -> dict:
                seen_configs.append(config)
                return {"messages": [AIMessage(content="configured limit")]}

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-recursion-limit",
            },
        )

    assert response.status_code == 200
    assert seen_configs == [
        {
            "configurable": {"thread_id": "thread-recursion-limit"},
            "recursion_limit": 250,
        }
    ]


def test_ai_chat_endpoint_falls_back_to_reasoning_content_when_content_is_empty(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def ainvoke(self, state: dict, config: dict) -> dict:
                return {
                    "messages": [
                        AIMessage(
                            content="",
                            additional_kwargs={
                                "reasoning_content": "你好！今天有什么可以帮你的吗？"
                            },
                        )
                    ]
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat",
            json={
                "selection_id": selection_id,
                "prompt": "你好",
                "thread_id": "thread-reasoning-fallback",
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "thread_id": "thread-reasoning-fallback",
        "content": "你好！今天有什么可以帮你的吗？",
    }


def test_ai_chat_endpoint_returns_structured_multimodal_content(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)
    content_blocks: list[str | dict[str, Any]] = [
        {
            "type": "text",
            "text": "你好！有什么我可以帮您的吗？",
            "index": 0,
            "extras": {},
        },
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="},
            "index": 1,
            "extras": {"source": "model"},
        },
    ]

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def ainvoke(self, state: dict, config: dict) -> dict:
                return {"messages": [AIMessage(content=content_blocks)]}

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-multimodal",
            },
        )

    assert response.status_code == 200
    assert response.json() == {
        "thread_id": "thread-multimodal",
        "content": content_blocks,
    }


def test_ai_chat_histories_endpoint_returns_latest_thread_summaries(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        old_checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="旧会话第一条用户消息"),
                AIMessage(content="旧会话回复"),
            ],
        )
        old_latest_checkpoint = _message_checkpoint(
            "00000000000000000000000000000003.0000000000000001",
            [
                HumanMessage(content="旧会话第一条用户消息"),
                AIMessage(content="旧会话最新回复"),
            ],
        )
        new_checkpoint = _message_checkpoint(
            "00000000000000000000000000000002.0000000000000001",
            [
                HumanMessage(content="新会话第一条用户消息"),
                AIMessage(content="新会话回复"),
            ],
        )

        old_config = checkpointer.put(
            {"configurable": {"thread_id": "thread-old"}},
            old_checkpoint,
            {"source": "input", "step": -1, "run_id": "run-old-1", "parents": {}},
            old_checkpoint["channel_versions"],
        )
        checkpointer.put(
            old_config,
            old_latest_checkpoint,
            {
                "source": "loop",
                "step": 0,
                "run_id": "run-old-2",
                "parents": {"": old_checkpoint["id"]},
            },
            old_latest_checkpoint["channel_versions"],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-new"}},
            new_checkpoint,
            {"source": "input", "step": -1, "run_id": "run-new", "parents": {}},
            new_checkpoint["channel_versions"],
        )

        response = client.get("/ai/chats", params={"limit": 10, "offset": 0})

    assert response.status_code == 200
    payload = response.json()
    assert payload["limit"] == 10
    assert payload["offset"] == 0
    assert [item["thread_id"] for item in payload["items"]] == [
        "thread-old",
        "thread-new",
    ]
    assert payload["items"][0]["title"] == "旧会话第一条用户消息"
    assert payload["items"][0]["last_message_preview"] == "旧会话最新回复"
    assert payload["items"][0]["message_count"] == 2
    assert payload["items"][0]["updated_at"]


def test_ai_chat_history_endpoint_returns_normalized_messages(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="请搜索 OfferPilot"),
                AIMessage(content="我会先搜索。"),
                ToolMessage(
                    content="搜索结果",
                    tool_call_id="call-1",
                    name="custom_tool",
                    status="success",
                ),
                AIMessage(content="OfferPilot 是一个求职辅助服务。"),
            ],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-history"}},
            checkpoint,
            {"source": "input", "step": -1, "run_id": "run-history", "parents": {}},
            checkpoint["channel_versions"],
        )

        response = client.get("/ai/chats/thread-history/history")

    assert response.status_code == 200
    payload = response.json()
    assert payload["thread_id"] == "thread-history"
    assert payload["title"] == "请搜索 OfferPilot"
    assert payload["last_message_preview"] == "OfferPilot 是一个求职辅助服务。"
    assert payload["message_count"] == 4
    assert payload["messages"] == [
        {
            "role": "user",
            "type": "human",
            "content": "请搜索 OfferPilot",
        },
        {
            "role": "assistant",
            "type": "ai",
            "content": "我会先搜索。",
        },
        {
            "role": "tool",
            "type": "tool",
            "content": "搜索结果",
            "name": "custom_tool",
            "tool_call_id": "call-1",
            "status": "success",
        },
        {
            "role": "assistant",
            "type": "ai",
            "content": "OfferPilot 是一个求职辅助服务。",
        },
    ]


def test_ai_chat_history_hides_compaction_sidecar_and_reports_success_marker(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="原始用户消息"),
                AIMessage(content="原始助手消息"),
            ],
        )
        checkpoint["channel_values"]["context_compaction"] = {
            "messages": [
                SystemMessage(content="[Historical context summary]\n隐藏摘要"),
                HumanMessage(content="紧凑视图中的最近消息"),
            ],
            "source_message_count": 2,
            "source_message_ids": [None, None],
            "status": "complete",
            "auto_compacted": True,
        }
        context_version = f"context.{uuid4().hex[:16]}"
        checkpoint["channel_versions"]["context_compaction"] = context_version
        checkpoint["updated_channels"].append("context_compaction")
        checkpointer.put(
            {"configurable": {"thread_id": "thread-history-compacted"}},
            checkpoint,
            {
                "source": "input",
                "step": -1,
                "run_id": "run-history-compacted",
                "parents": {},
            },
            checkpoint["channel_versions"],
        )

        list_response = client.get("/ai/chats", params={"limit": 10, "offset": 0})
        detail_response = client.get("/ai/chats/thread-history-compacted/history")

    assert list_response.status_code == 200
    compacted_item = next(
        item
        for item in list_response.json()["items"]
        if item["thread_id"] == "thread-history-compacted"
    )
    assert compacted_item["context_compacted"] is True
    assert detail_response.status_code == 200
    payload = detail_response.json()
    assert payload["context_compacted"] is True
    assert [message["content"] for message in payload["messages"]] == [
        "原始用户消息",
        "原始助手消息",
    ]
    assert "隐藏摘要" not in detail_response.text


def test_ai_chat_history_returns_reasoning_content_when_assistant_content_is_empty(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="你好"),
                AIMessage(
                    content="",
                    additional_kwargs={
                        "reasoning_content": "你好！今天有什么可以帮你的吗？"
                    },
                ),
            ],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-history-reasoning"}},
            checkpoint,
            {
                "source": "input",
                "step": -1,
                "run_id": "run-history-reasoning",
                "parents": {},
            },
            checkpoint["channel_versions"],
        )

        list_response = client.get("/ai/chats", params={"limit": 10, "offset": 0})
        detail_response = client.get("/ai/chats/thread-history-reasoning/history")

    assert list_response.status_code == 200
    list_payload = list_response.json()
    assert list_payload["items"][0]["thread_id"] == "thread-history-reasoning"
    assert (
        list_payload["items"][0]["last_message_preview"]
        == "你好！今天有什么可以帮你的吗？"
    )

    assert detail_response.status_code == 200
    detail_payload = detail_response.json()
    assert detail_payload["last_message_preview"] == "你好！今天有什么可以帮你的吗？"
    assert detail_payload["messages"][-1] == {
        "role": "assistant",
        "type": "ai",
        "content": "",
        "reasoning": "你好！今天有什么可以帮你的吗？",
    }


def test_ai_chat_history_keeps_assistant_content_and_reasoning_separate(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="搜索 DeepSeek"),
                AIMessage(
                    content="好的，我先搜索。",
                    additional_kwargs={
                        "reasoning_content": "需要先查询最新信息。",
                        "reasoning_duration_ms": 12000,
                    },
                ),
                ToolMessage(
                    content="搜索结果",
                    tool_call_id="call-search",
                    name="custom_tool",
                    status="success",
                ),
            ],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-history-split-reasoning"}},
            checkpoint,
            {
                "source": "input",
                "step": -1,
                "run_id": "run-history-split-reasoning",
                "parents": {},
            },
            checkpoint["channel_versions"],
        )

        response = client.get("/ai/chats/thread-history-split-reasoning/history")

    assert response.status_code == 200
    payload = response.json()
    assert payload["messages"][1] == {
        "role": "assistant",
        "type": "ai",
        "content": "好的，我先搜索。",
        "reasoning": "需要先查询最新信息。",
        "reasoning_duration_ms": 12000,
    }


@pytest.mark.parametrize(
    "reasoning_block",
    [
        {
            "type": "reasoning",
            "summary": [{"type": "summary_text", "text": "先分析问题。"}],
        },
        {"type": "reasoning", "text": "先分析问题。"},
        {"type": "reasoning", "reasoning": "先分析问题。"},
        {
            "type": "thinking",
            "thinking": "先分析问题。",
            "signature": "opaque-signature",
        },
        {"type": "reasoning_text", "text": "先分析问题。"},
        {"type": "summary_text", "text": "先分析问题。"},
    ],
)
@pytest.mark.parametrize("serialized", [False, True])
def test_ai_chat_history_restores_content_block_reasoning_and_duration(
    temporary_app_config: Config, reasoning_block: dict[str, Any], serialized: bool
) -> None:
    from agent.graphs.model_call import ModelCallGraph

    content = [reasoning_block, {"type": "text", "text": "这是答案。"}]
    assistant = AIMessage(content=content)
    assert ModelCallGraph._record_reasoning_duration(assistant, 1350)
    saved_message = assistant.model_dump() if serialized else assistant
    with TestClient(create_app(temporary_app_config)) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [HumanMessage(content="问题"), saved_message],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "block-history"}},
            checkpoint,
            {"source": "loop", "step": 0, "parents": {}},
            checkpoint["channel_versions"],
        )
        response = client.get("/ai/chats/block-history/history")
        assert response.status_code == 200
        restored = response.json()["messages"][1]
        assert restored["content"] == content
        assert restored["reasoning"] == "先分析问题。"
        assert restored["reasoning_duration_ms"] == 1350
        assert response.json()["last_message_preview"] == "这是答案。"
        listed = client.get("/ai/chats").json()["items"][0]
        assert listed["last_message_preview"] == "这是答案。"


def test_ai_chat_history_summarizes_web_search_tool_messages(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="搜索 DeepSeek"),
                ToolMessage(
                    content=[
                        {
                            "type": "text",
                            "text": (
                                "Title: DeepSeek News\n"
                                "URL: https://example.com/deepseek\n"
                                "Favicon: https://example.com/favicon.ico\n"
                                "Text: private page text"
                            ),
                        }
                    ],
                    tool_call_id="call-search",
                    name="web_search",
                    status="success",
                ),
                AIMessage(content="搜索完成。"),
            ],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-history-search"}},
            checkpoint,
            {
                "source": "input",
                "step": -1,
                "run_id": "run-history-search",
                "parents": {},
            },
            checkpoint["channel_versions"],
        )

        response = client.get("/ai/chats/thread-history-search/history")

    assert response.status_code == 200
    tool_message = response.json()["messages"][1]
    assert tool_message == {
        "role": "tool",
        "type": "tool",
        "content": [
            {
                "url": "https://example.com/deepseek",
                "title": "DeepSeek News",
                "favicon": "https://example.com/favicon.ico",
            }
        ],
        "name": "web_search",
        "tool_call_id": "call-search",
        "status": "success",
    }
    assert "private page text" not in _payload_text(response)


def test_ai_chat_history_summarizes_query_tool_message(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="需要我选择下一步"),
                ToolMessage(
                    content=json.dumps(
                        {
                            "choice": "firstChoice",
                            "note": "按推荐方案继续。",
                        },
                        ensure_ascii=False,
                    ),
                    artifact={
                        "question": "下一步要怎么处理？",
                        "firstChoice": "使用推荐方案",
                        "firstChoiceDescription": "按系统推荐的完整方案继续推进。",
                        "secondChoice": "只做后端",
                        "secondChoiceDescription": "只处理后端协议和测试。",
                        "thirdChoice": "暂不处理",
                        "thirdChoiceDescription": "先暂停这次调整。",
                        "internal": "should be hidden",
                    },
                    tool_call_id="call-query",
                    name="query",
                    status="success",
                ),
                AIMessage(content="继续处理。"),
            ],
        )
        raw_tool_message = checkpoint["channel_values"]["messages"][1]
        assert raw_tool_message.content == json.dumps(
            {
                "choice": "firstChoice",
                "note": "按推荐方案继续。",
            },
            ensure_ascii=False,
        )
        assert "question" not in raw_tool_message.content
        assert "firstChoiceDescription" not in raw_tool_message.content
        assert "使用推荐方案" not in raw_tool_message.content
        checkpointer.put(
            {"configurable": {"thread_id": "thread-history-query"}},
            checkpoint,
            {
                "source": "input",
                "step": -1,
                "run_id": "run-history-query",
                "parents": {},
            },
            checkpoint["channel_versions"],
        )

        response = client.get("/ai/chats/thread-history-query/history")

    assert response.status_code == 200
    tool_message = response.json()["messages"][1]
    assert tool_message == {
        "role": "tool",
        "type": "tool",
        "content": {
            "question": "下一步要怎么处理？",
            "choice": "firstChoice",
            "note": "按推荐方案继续。",
            "firstChoice": "使用推荐方案",
            "firstChoiceDescription": "按系统推荐的完整方案继续推进。",
            "secondChoice": "只做后端",
            "secondChoiceDescription": "只处理后端协议和测试。",
            "thirdChoice": "暂不处理",
            "thirdChoiceDescription": "先暂停这次调整。",
        },
        "name": "query",
        "tool_call_id": "call-query",
        "status": "success",
    }
    assert "should be hidden" not in _payload_text(response)


def test_ai_chat_history_summarizes_web_fetch_tool_messages(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="读取 DeepSeek 文档"),
                ToolMessage(
                    content=(
                        "[Result(url='https://api-docs.deepseek.com/zh-cn/', "
                        "title='DeepSeek API Docs', "
                        "favicon='https://api-docs.deepseek.com/favicon.ico', "
                        "text='private page text')]"
                    ),
                    tool_call_id="call-fetch",
                    name="web_fetch_exa",
                    status="success",
                ),
                AIMessage(content="读取完成。"),
            ],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-history-fetch"}},
            checkpoint,
            {
                "source": "input",
                "step": -1,
                "run_id": "run-history-fetch",
                "parents": {},
            },
            checkpoint["channel_versions"],
        )

        response = client.get("/ai/chats/thread-history-fetch/history")

    assert response.status_code == 200
    tool_message = response.json()["messages"][1]
    assert tool_message == {
        "role": "tool",
        "type": "tool",
        "content": [
            {
                "url": "https://api-docs.deepseek.com/zh-cn/",
                "title": "DeepSeek API Docs",
                "favicon": "https://api-docs.deepseek.com/favicon.ico",
            }
        ],
        "name": "web_fetch_exa",
        "tool_call_id": "call-fetch",
        "status": "success",
    }
    assert "private page text" not in _payload_text(response)


def test_ai_chat_history_endpoint_returns_404_for_missing_thread(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        response = client.get(
            "/ai/chats/missing-thread/history",
            headers={"Accept-Language": "en-US"},
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "Chat history not found: missing-thread"


def test_ai_chat_history_delete_endpoint_removes_thread_checkpoints(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        checkpointer = cast(FastAPI, client.app).state.checkpointer
        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(content="待删除会话"),
                AIMessage(content="待删除回复"),
            ],
        )
        other_checkpoint = _message_checkpoint(
            "00000000000000000000000000000002.0000000000000001",
            [
                HumanMessage(content="保留会话"),
                AIMessage(content="保留回复"),
            ],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-delete"}},
            checkpoint,
            {"source": "input", "step": -1, "run_id": "run-delete", "parents": {}},
            checkpoint["channel_versions"],
        )
        checkpointer.put(
            {"configurable": {"thread_id": "thread-keep"}},
            other_checkpoint,
            {"source": "input", "step": -1, "run_id": "run-keep", "parents": {}},
            other_checkpoint["channel_versions"],
        )

        response = client.delete("/ai/chats/thread-delete")
        deleted_history = client.get("/ai/chats/thread-delete/history")
        remaining_history = client.get("/ai/chats/thread-keep/history")
        saved = checkpointer.get_tuple({"configurable": {"thread_id": "thread-delete"}})

    assert response.status_code == 204
    assert response.content == b""
    assert saved is None
    assert deleted_history.status_code == 404
    assert remaining_history.status_code == 200
    assert remaining_history.json()["thread_id"] == "thread-keep"


def test_ai_chat_history_delete_endpoint_returns_404_for_missing_thread(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        response = client.delete(
            "/ai/chats/missing-thread",
            headers={"Accept-Language": "en-US"},
        )

    assert response.status_code == 404
    assert response.json()["detail"] == "Chat history not found: missing-thread"


@pytest.mark.parametrize("encode_prompt", [False, True])
def test_ai_chat_stream_endpoint_accepts_multipart_text_file_and_lists_chat_files(
    temporary_app_config: Config,
    workspace_tmp_dir: Path,
    encode_prompt: bool,
) -> None:
    app = create_app(temporary_app_config)
    seen_states: list[dict] = []

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)
        file_path = workspace_tmp_dir / "notes.md"
        file_path.write_text("alpha\nbeta", encoding="utf-8")

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                seen_states.append(state)
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        prompt = "  请总结附件\n禁止编造经历  "
        form = {"selection_id": str(selection_id), "thread_id": "thread-text-file"}
        if encode_prompt:
            form["command"] = json.dumps({"type": "prompt", "prompt": prompt})
        else:
            form["prompt"] = prompt
        with file_path.open("rb") as uploaded:
            response = client.post(
                "/ai/chat/stream",
                data=form,
                files={"files": ("notes.md", uploaded, "text/markdown")},
            )

        files_response = client.get("/ai/files")

    assert response.status_code == 200
    assert files_response.status_code == 200
    listed_files = files_response.json()
    assert len(listed_files) == 1
    assert listed_files[0]["original_filename"] == "notes.md"
    assert listed_files[0]["reference_count"] == 1
    assert '"requires_image_input": false' in _payload_text(response)
    assert '"original_filename": "notes.md"' in _payload_text(response)
    assert '"injection_mode": "text"' in _payload_text(response)

    human_message = seen_states[0]["messages"][0]
    assert human_message.additional_kwargs["display_content"] == prompt
    assert (
        human_message.additional_kwargs["attachments"][0]["original_filename"]
        == "notes.md"
    )
    assert isinstance(human_message.content, list)
    assert "notes.md" in human_message.content[0]["text"]
    assert human_message.content[0]["text"].startswith(prompt)
    assert "alpha" in human_message.content[1]["text"]


def test_ai_chat_stream_endpoint_accepts_attachment_without_prompt(
    temporary_app_config: Config,
    workspace_tmp_dir: Path,
) -> None:
    app = create_app(temporary_app_config)
    seen_states: list[dict] = []

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)
        file_path = workspace_tmp_dir / "attachment-only.md"
        file_path.write_text("alpha\nbeta", encoding="utf-8")

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                seen_states.append(state)
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        with file_path.open("rb") as uploaded:
            response = client.post(
                "/ai/chat/stream",
                data={
                    "selection_id": str(selection_id),
                    "thread_id": "thread-attachment-only",
                },
                files={"files": ("attachment-only.md", uploaded, "text/markdown")},
            )

    assert response.status_code == 200
    assert '"original_filename": "attachment-only.md"' in _payload_text(response)

    human_message = seen_states[0]["messages"][0]
    assert human_message.additional_kwargs["display_content"] == ""
    assert isinstance(human_message.content, list)
    assert "请分析这些附件内容。" in human_message.content[0]["text"]
    assert "attachment-only.md" in human_message.content[0]["text"]
    assert "alpha" in human_message.content[1]["text"]


def test_ai_chat_stream_endpoint_stores_image_reference_before_model_selection(
    temporary_app_config: Config,
    workspace_tmp_dir: Path,
) -> None:
    app = create_app(temporary_app_config)
    seen_states: list[dict] = []

    with TestClient(app) as client:
        selection_id = _create_model_selection(
            client,
            provider_name="vision-openai",
            model_name="gpt-4o-vision",
            supports_image_input=True,
        )
        file_path = workspace_tmp_dir / "flash.png"
        from PIL import Image

        Image.new("RGB", (2, 2), "blue").save(file_path)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                seen_states.append(state)
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        with file_path.open("rb") as uploaded:
            response = client.post(
                "/ai/chat/stream",
                data={
                    "selection_id": str(selection_id),
                    "prompt": "解析图片",
                    "thread_id": "thread-image-file",
                },
                files={"files": ("flash.png", uploaded, "image/png")},
            )

    assert response.status_code == 200
    assert '"requires_image_input": false' in _payload_text(response)
    assert '"original_filename": "flash.png"' in _payload_text(response)
    assert '"injection_mode": "media"' in _payload_text(response)

    human_message = seen_states[0]["messages"][0]
    assert human_message.additional_kwargs["display_content"] == "解析图片"
    assert (
        human_message.additional_kwargs["attachments"][0]["original_filename"]
        == "flash.png"
    )
    assert isinstance(human_message.content, list)
    assert human_message.content[0]["type"] == "text"
    assert "flash.png" in human_message.content[0]["text"]
    assert len(human_message.content) == 1
    assert "base64" not in str(human_message)


def test_ai_chat_history_prefers_display_content_and_returns_attachments(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        session = cast(FastAPI, client.app).state.database.get_session_factory()()
        try:
            session.add(
                ChatFileORM(
                    id="A1B2C3",
                    storage_path="data/chat_files/a1b2c3.md",
                    original_filename="notes.md",
                    media_type="text/markdown",
                    size_bytes=12,
                )
            )
            session.add(
                ChatThreadFileORM(
                    thread_id="thread-display-content",
                    file_id="A1B2C3",
                    injection_mode="text",
                )
            )
            session.commit()
        finally:
            session.close()

        checkpoint = _message_checkpoint(
            "00000000000000000000000000000001.0000000000000001",
            [
                HumanMessage(
                    content=[
                        {"type": "text", "text": "用户不可见的隐藏附件正文"},
                    ],
                    additional_kwargs={
                        "display_content": "用户可见提问",
                        "attachments": [
                            {
                                "file_id": "A1B2C3",
                                "original_filename": "notes.md",
                                "media_type": "text/markdown",
                                "injection_mode": "text",
                            }
                        ],
                    },
                ),
                AIMessage(content="处理完成。"),
            ],
        )
        cast(FastAPI, client.app).state.checkpointer.put(
            {"configurable": {"thread_id": "thread-display-content"}},
            checkpoint,
            {
                "source": "input",
                "step": -1,
                "run_id": "run-display-content",
                "parents": {},
            },
            checkpoint["channel_versions"],
        )

        response = client.get("/ai/chats/thread-display-content/history")

    assert response.status_code == 200
    payload = response.json()
    assert payload["attachment_count"] == 1
    assert payload["requires_image_input"] is False
    assert payload["messages"][0] == {
        "role": "user",
        "type": "human",
        "content": "用户可见提问",
        "attachments": [
            {
                "file_id": "A1B2C3",
                "original_filename": "notes.md",
                "media_type": "text/markdown",
                "injection_mode": "text",
            }
        ],
    }
    assert "隐藏附件正文" not in _payload_text(response)


def test_ai_chat_history_delete_endpoint_keeps_reused_files_until_last_thread_deleted(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        upload_dir = Path(temporary_app_config.chat_file_upload_dir)
        upload_dir.mkdir(parents=True, exist_ok=True)
        stored_path = upload_dir / "shared.txt"
        stored_path.write_text("shared content", encoding="utf-8")

        session = cast(FastAPI, client.app).state.database.get_session_factory()()
        try:
            session.add(
                ChatFileORM(
                    id="SHARED",
                    storage_path=str(stored_path),
                    original_filename="shared.txt",
                    media_type="text/plain",
                    size_bytes=len("shared content"),
                )
            )
            session.add_all(
                [
                    ChatThreadFileORM(
                        thread_id="thread-file-a",
                        file_id="SHARED",
                        injection_mode="text",
                    ),
                    ChatThreadFileORM(
                        thread_id="thread-file-b",
                        file_id="SHARED",
                        injection_mode="text",
                    ),
                ]
            )
            session.commit()
        finally:
            session.close()

        for thread_id in ("thread-file-a", "thread-file-b"):
            checkpoint = _message_checkpoint(
                f"{uuid4().hex}.0000000000000001",
                [HumanMessage(content=f"会话 {thread_id}")],
            )
            cast(FastAPI, client.app).state.checkpointer.put(
                {"configurable": {"thread_id": thread_id}},
                checkpoint,
                {
                    "source": "input",
                    "step": -1,
                    "run_id": f"run-{thread_id}",
                    "parents": {},
                },
                checkpoint["channel_versions"],
            )

        first_delete = client.delete("/ai/chats/thread-file-a")
        files_after_first_delete = client.get("/ai/files")
        second_delete = client.delete("/ai/chats/thread-file-b")
        files_after_second_delete = client.get("/ai/files")

    assert first_delete.status_code == 204
    assert second_delete.status_code == 204
    assert files_after_first_delete.status_code == 200
    assert len(files_after_first_delete.json()) == 1
    assert files_after_second_delete.status_code == 200
    assert files_after_second_delete.json() == []
    assert stored_path.exists() is False


def test_ai_chat_endpoints_allow_non_vision_model_when_thread_requires_image_input(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        vision_selection_id = _create_model_selection(
            client,
            provider_name="vision-openai",
            model_name="gpt-4o-vision",
            supports_image_input=True,
        )
        text_selection_id = _create_model_selection(
            client,
            provider_name="text-openai",
            model_name="gpt-4o-text",
            supports_image_input=False,
        )

        image_path = Path(temporary_app_config.chat_file_upload_dir)
        image_path.mkdir(parents=True, exist_ok=True)
        (image_path / "vision.png").write_bytes(b"fake-png")

        session = cast(FastAPI, client.app).state.database.get_session_factory()()
        try:
            session.add(
                ChatFileORM(
                    id="IMG001",
                    storage_path=str(image_path / "vision.png"),
                    original_filename="vision.png",
                    media_type="image/png",
                    size_bytes=8,
                )
            )
            session.add(
                ChatThreadFileORM(
                    thread_id="thread-requires-vision",
                    file_id="IMG001",
                    injection_mode="image",
                )
            )
            session.commit()
        finally:
            session.close()

        class FakeSupervisorAgent:
            async def ainvoke(self, state: dict, config: dict) -> dict:
                return {"messages": [AIMessage(content="text ok")]}

            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="vision ok")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": text_selection_id,
                "prompt": "继续分析",
                "thread_id": "thread-requires-vision",
            },
        )

        basic_response = client.post(
            "/ai/chat",
            json={
                "selection_id": text_selection_id,
                "prompt": "继续分析",
                "thread_id": "thread-requires-vision",
            },
        )

        allowed_response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": vision_selection_id,
                "prompt": "继续分析",
                "thread_id": "thread-requires-vision",
            },
        )

    assert response.status_code == 200
    assert '"requires_image_input": true' in _payload_text(response)
    assert basic_response.status_code == 200
    assert basic_response.json()["content"] == "text ok"
    assert allowed_response.status_code == 200


def test_ai_chat_endpoint_returns_404_for_missing_selection(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        response = client.post(
            "/ai/chat",
            json={
                "selection_id": 999,
                "prompt": "hello",
            },
        )

    assert response.status_code == 404


def test_ai_chat_stream_endpoint_returns_sse_final_event(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                assert version == "v2"
                assert config == {
                    "configurable": {"thread_id": "thread-stream"},
                    "recursion_limit": 100,
                }
                assert state["messages"][0].content == "hello"
                yield {
                    "event": "on_chat_model_stream",
                    "data": {"chunk": AIMessageChunk(content="streamed ")},
                }
                yield {
                    "event": "on_chat_model_stream",
                    "data": {"chunk": AIMessageChunk(content="response")},
                }
                yield {
                    "event": "on_chain_end",
                    "data": {
                        "output": {"messages": [AIMessage(content="streamed response")]}
                    },
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-stream",
            },
        )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert (
        'event: thread\ndata: {"thread_id": "thread-stream", '
        '"resolved_attachments": [], "attachment_count": 0, '
        '"requires_image_input": false}' in _payload_text(response)
    )
    assert (
        'event: token\ndata: {"thread_id": "thread-stream", "content": "streamed "}'
        in _payload_text(response)
    )
    assert (
        'event: token\ndata: {"thread_id": "thread-stream", "content": "response"}'
        in _payload_text(response)
    )
    assert (
        'event: final\ndata: {"thread_id": "thread-stream", "content": "streamed response"}'
        in _payload_text(response)
    )


def test_ai_chat_stream_endpoint_returns_reasoning_event(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_chat_model_stream",
                    "data": {
                        "chunk": AIMessageChunk(
                            content="",
                            additional_kwargs={"reasoning_content": "正在分析问题。"},
                        )
                    },
                }
                yield {
                    "event": "on_chat_model_stream",
                    "data": {"chunk": AIMessageChunk(content="最终答案")},
                }
                yield {
                    "event": "on_custom_event",
                    "name": "on_reasoning_done",
                    "data": {"duration_ms": 12000},
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="最终答案")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-reasoning",
            },
        )

    assert response.status_code == 200
    assert (
        'event: reasoning\ndata: {"thread_id": "thread-reasoning", '
        '"content": "正在分析问题。"}' in _payload_text(response)
    )
    assert (
        'event: token\ndata: {"thread_id": "thread-reasoning", '
        '"content": "最终答案"}' in _payload_text(response)
    )
    assert (
        'event: reasoning_done\ndata: {"thread_id": "thread-reasoning", '
        '"duration_ms": 12000}' in _payload_text(response)
    )
    assert (
        'event: final\ndata: {"thread_id": "thread-reasoning", '
        '"content": "最终答案"}' in _payload_text(response)
    )


def test_ai_chat_stream_endpoint_returns_context_compaction_lifecycle_events(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                del state, config, version
                for phase in ("started", "completed", "failed"):
                    yield {
                        "event": "on_custom_event",
                        "name": "on_context_compaction",
                        "data": {"phase": phase},
                    }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-context-compaction-events",
            },
        )

    assert response.status_code == 200
    for phase in ("started", "completed", "failed"):
        assert (
            f'event: context_compaction\ndata: {{"thread_id": "thread-context-compaction-events", "phase": "{phase}"}}'
            in _payload_text(response)
        )


def test_ai_chat_stream_endpoint_falls_back_to_reasoning_content_when_final_content_is_empty(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_chat_model_stream",
                    "data": {
                        "chunk": AIMessageChunk(
                            content="",
                            additional_kwargs={
                                "reasoning_content": "你好！今天有什么可以帮你的吗？"
                            },
                        )
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {
                        "output": {
                            "messages": [
                                AIMessage(
                                    content="",
                                    additional_kwargs={
                                        "reasoning_content": "你好！今天有什么可以帮你的吗？"
                                    },
                                )
                            ]
                        }
                    },
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "你好",
                "thread_id": "thread-stream-reasoning-fallback",
            },
        )

    assert response.status_code == 200
    assert (
        'event: reasoning\ndata: {"thread_id": "thread-stream-reasoning-fallback", '
        '"content": "你好！今天有什么可以帮你的吗？"}' in _payload_text(response)
    )
    assert (
        'event: final\ndata: {"thread_id": "thread-stream-reasoning-fallback", '
        '"content": "你好！今天有什么可以帮你的吗？"}' in _payload_text(response)
    )


def test_ai_chat_stream_endpoint_returns_structured_final_content(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)
    content_blocks: list[str | dict[str, Any]] = [
        {
            "type": "text",
            "text": "你好！有什么我可以帮您的吗？",
            "index": 0,
            "extras": {},
        },
        {
            "type": "image_url",
            "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="},
            "index": 1,
            "extras": {},
        },
    ]

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_chat_model_stream",
                    "data": {"chunk": AIMessageChunk(content=content_blocks)},
                }
                yield {
                    "event": "on_chain_end",
                    "data": {
                        "output": {"messages": [AIMessage(content=content_blocks)]}
                    },
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-stream-multimodal",
            },
        )

    assert response.status_code == 200
    assert (
        'event: token\ndata: {"thread_id": "thread-stream-multimodal", '
        '"content": "你好！有什么我可以帮您的吗？"}' in _payload_text(response)
    )
    assert (
        'event: final\ndata: {"thread_id": "thread-stream-multimodal", '
        '"content": [{"type": "text", "text": "你好！有什么我可以帮您的吗？", '
        '"index": 0, "extras": {}}, {"type": "image_url", "image_url": '
        '{"url": "data:image/png;base64,iVBORw0KGgo="}, "index": 1, "extras": {}}]}'
        in _payload_text(response)
    )


def test_ai_chat_stream_endpoint_returns_tool_events(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_start",
                    "name": "custom_tool",
                    "data": {"input": {"query": "OfferPilot"}},
                }
                yield {
                    "event": "on_tool_end",
                    "name": "custom_tool",
                    "data": {"output": "search result"},
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-tools",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_start\ndata: {"thread_id": "thread-tools", "tool_name": "custom_tool", "input": {"query": "OfferPilot"}}'
        in _payload_text(response)
    )
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-tools", "tool_name": "custom_tool", "output": "search result"}'
        in _payload_text(response)
    )
    assert (
        'event: final\ndata: {"thread_id": "thread-tools", "content": "done"}'
        in _payload_text(response)
    )


def test_ai_chat_stream_endpoint_summarizes_web_search_tool_output(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    class FakeSearchResult:
        def __init__(
            self,
            *,
            url: str,
            title: str | None = None,
            favicon: str | None = None,
            highlights: list[str] | None = None,
        ) -> None:
            self.url = url
            self.title = title
            self.favicon = favicon
            self.highlights = highlights

    class FakeSearchResponse:
        def __init__(self) -> None:
            self.results = [
                FakeSearchResult(
                    url="https://example.com/a",
                    title="Example A",
                    favicon="https://example.com/favicon.ico",
                    highlights=["private highlight"],
                ),
                FakeSearchResult(
                    url="https://example.com/b",
                    title="Example B",
                    highlights=["another private highlight"],
                ),
            ]
            self.cost_dollars = {"total": 1}

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_search_exa",
                    "data": {"output": FakeSearchResponse()},
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-web-search-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-web-search-summary", '
        '"tool_name": "web_search_exa", "output": [{"url": "https://example.com/a", '
        '"title": "Example A", "favicon": "https://example.com/favicon.ico"}, '
        '{"url": "https://example.com/b", "title": "Example B"}]}'
        in _payload_text(response)
    )
    assert "private highlight" not in _payload_text(response)
    assert "cost_dollars" not in _payload_text(response)


def test_ai_chat_stream_endpoint_summarizes_find_similar_tool_output(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "find_similar_exa",
                    "data": {
                        "output": {
                            "results": [
                                {
                                    "url": "https://example.com/similar",
                                    "title": "Similar Page",
                                    "favicon": "https://example.com/favicon.ico",
                                    "text": "private page text",
                                    "score": 0.98,
                                }
                            ],
                            "cost_dollars": {"total": 1},
                        }
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-find-similar-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-find-similar-summary", '
        '"tool_name": "find_similar_exa", "output": [{"url": "https://example.com/similar", '
        '"title": "Similar Page", "favicon": "https://example.com/favicon.ico"}]}'
        in _payload_text(response)
    )
    assert "private page text" not in _payload_text(response)
    assert "cost_dollars" not in _payload_text(response)


def test_ai_chat_stream_endpoint_summarizes_search_tool_message_text_output(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_search_exa",
                    "data": {
                        "output": ToolMessage(
                            content=(
                                "Title: Example A\n"
                                "URL: https://example.com/a\n"
                                "ID: result-a\n"
                                "Favicon: https://example.com/favicon.ico\n"
                                "Highlights: ['private highlight']\n\n"
                                "Title: Example B\n"
                                "URL: https://example.com/b\n"
                                "ID: result-b\n"
                                "Favicon: None\n"
                                "Text: private page text"
                            ),
                            tool_call_id="call-1",
                            name="web_search_exa",
                            status="success",
                        )
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-search-text-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-search-text-summary", '
        '"tool_name": "web_search_exa", "output": [{"url": "https://example.com/a", '
        '"title": "Example A", "favicon": "https://example.com/favicon.ico"}, '
        '{"url": "https://example.com/b", "title": "Example B"}]}'
        in _payload_text(response)
    )
    assert "private highlight" not in _payload_text(response)
    assert "private page text" not in _payload_text(response)


def test_ai_chat_stream_endpoint_summarizes_mcp_web_search_text_blocks(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_search",
                    "data": {
                        "output": [
                            {
                                "type": "text",
                                "text": (
                                    "Title: MCP Example A\n"
                                    "URL: https://example.com/mcp-a\n"
                                    "Favicon: https://example.com/favicon.ico\n"
                                    "Text: private page text\n\n"
                                    "Title: MCP Example B\n"
                                    "URL: https://example.com/mcp-b\n"
                                    "Favicon: None"
                                ),
                            }
                        ]
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-mcp-web-search-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-mcp-web-search-summary", '
        '"tool_name": "web_search", "output": [{"url": "https://example.com/mcp-a", '
        '"title": "MCP Example A", "favicon": "https://example.com/favicon.ico"}, '
        '{"url": "https://example.com/mcp-b", "title": "MCP Example B"}]}'
        in _payload_text(response)
    )
    assert "private page text" not in _payload_text(response)


def test_ai_chat_stream_endpoint_summarizes_web_search_json_string_output(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_search",
                    "data": {
                        "output": (
                            '[{"url": "https://example.com/json", '
                            '"title": "JSON Result", '
                            '"favicon": "https://example.com/favicon.ico", '
                            '"text": "private page text"}]'
                        )
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-web-search-json-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-web-search-json-summary", '
        '"tool_name": "web_search", "output": [{"url": "https://example.com/json", '
        '"title": "JSON Result", "favicon": "https://example.com/favicon.ico"}]}'
        in _payload_text(response)
    )
    assert "private page text" not in _payload_text(response)


def test_ai_chat_stream_endpoint_summarizes_wrapped_exa_json_outputs(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    wrapped_outputs = [
        (
            "web_search_exa",
            "thread-wrapped-web-search",
            {
                "query": "private search query",
                "results": [
                    {
                        "rank": 1,
                        "url": "https://example.com/search",
                        "title": "Wrapped Search",
                        "favicon": "https://example.com/search.ico",
                        "text": "private search text",
                        "highlights": ["private search highlight"],
                    }
                ],
            },
            (
                '"tool_name": "web_search_exa", "output": '
                '[{"url": "https://example.com/search", '
                '"title": "Wrapped Search", '
                '"favicon": "https://example.com/search.ico"}]'
            ),
        ),
        (
            "web_fetch_exa",
            "thread-wrapped-web-fetch",
            {
                "fetch": ["https://example.com/fetch"],
                "results": [
                    {
                        "index": 0,
                        "url": "https://example.com/fetch",
                        "title": "Wrapped Fetch",
                        "favicon": "https://example.com/fetch.ico",
                        "text": "private fetch text",
                    }
                ],
            },
            (
                '"tool_name": "web_fetch_exa", "output": '
                '[{"url": "https://example.com/fetch", '
                '"title": "Wrapped Fetch", '
                '"favicon": "https://example.com/fetch.ico"}]'
            ),
        ),
        (
            "find_similar_exa",
            "thread-wrapped-find-similar",
            {
                "url": "https://example.com/source",
                "results": [
                    {
                        "rank": 1,
                        "url": "https://example.com/similar-wrapped",
                        "title": "Wrapped Similar",
                        "favicon": "https://example.com/similar.ico",
                        "score": 0.98,
                        "text": "private similar text",
                    }
                ],
            },
            (
                '"tool_name": "find_similar_exa", "output": '
                '[{"url": "https://example.com/similar-wrapped", '
                '"title": "Wrapped Similar", '
                '"favicon": "https://example.com/similar.ico"}]'
            ),
        ),
    ]

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        for tool_name, thread_id, tool_output, expected_summary in wrapped_outputs:

            class FakeSupervisorAgent:
                async def astream_events(
                    self,
                    state: dict,
                    config: dict,
                    *,
                    version: str,
                ):
                    yield {
                        "event": "on_tool_end",
                        "name": tool_name,
                        "data": {"output": json.dumps(tool_output, ensure_ascii=False)},
                    }
                    yield {
                        "event": "on_chain_end",
                        "data": {"output": {"messages": [AIMessage(content="done")]}},
                    }

            _install_agent(client, FakeSupervisorAgent())

            response = client.post(
                "/ai/chat/stream",
                json={
                    "selection_id": selection_id,
                    "prompt": "hello",
                    "thread_id": thread_id,
                },
            )

            assert response.status_code == 200
            assert expected_summary in _payload_text(response)
            assert "private search query" not in _payload_text(response)
            assert "private search text" not in _payload_text(response)
            assert "private search highlight" not in _payload_text(response)
            assert "private fetch text" not in _payload_text(response)
            assert "private similar text" not in _payload_text(response)
            assert '"rank"' not in _payload_text(response)
            assert '"index"' not in _payload_text(response)
            assert '"score"' not in _payload_text(response)
            if tool_name == "find_similar_exa":
                assert "https://example.com/source" not in _payload_text(response)


def test_ai_chat_stream_endpoint_summarizes_single_web_search_result_object(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_search",
                    "data": {
                        "output": {
                            "url": "https://example.com/single",
                            "title": "Single Result",
                            "favicon": "https://example.com/favicon.ico",
                            "text": "private page text",
                        }
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-web-search-single-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-web-search-single-summary", '
        '"tool_name": "web_search", "output": [{"url": "https://example.com/single", '
        '"title": "Single Result", "favicon": "https://example.com/favicon.ico"}]}'
        in _payload_text(response)
    )
    assert "private page text" not in _payload_text(response)


def test_ai_chat_stream_endpoint_returns_search_empty_marker_instead_of_empty_list(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_search",
                    "data": {"output": []},
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-web-search-empty-marker",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-web-search-empty-marker", '
        '"tool_name": "web_search", "output": {"message": "未提取到可展示的搜索链接"}}'
        in _payload_text(response)
    )
    assert '"output": []' not in _payload_text(response)


def test_ai_chat_stream_endpoint_summarizes_web_fetch_tool_output(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_fetch_exa",
                    "data": {
                        "output": (
                            "[Result(url='https://api-docs.deepseek.com/zh-cn/', "
                            "title='DeepSeek API Docs', "
                            "favicon='https://api-docs.deepseek.com/favicon.ico', "
                            "text='private page text')]"
                        )
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-web-fetch-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-web-fetch-summary", '
        '"tool_name": "web_fetch_exa", "output": '
        '[{"url": "https://api-docs.deepseek.com/zh-cn/", '
        '"title": "DeepSeek API Docs", '
        '"favicon": "https://api-docs.deepseek.com/favicon.ico"}]}'
        in _payload_text(response)
    )
    assert "private page text" not in _payload_text(response)


def test_ai_chat_stream_endpoint_returns_tool_error_event(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "web_search_exa",
                    "data": {
                        "output": ToolMessage(
                            content="tool failed",
                            tool_call_id="call-1",
                            name="web_search_exa",
                            status="error",
                        )
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="fallback")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-tool-error",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_error\ndata: {"thread_id": "thread-tool-error", "tool_name": "web_search_exa", "detail": "网页工具调用失败，请稍后重试。"}'
        in _payload_text(response)
    )
    assert (
        'event: final\ndata: {"thread_id": "thread-tool-error", "content": "fallback"}'
        in _payload_text(response)
    )


def test_ai_chat_stream_endpoint_summarizes_query_tool_output(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)

        class FakeSupervisorAgent:
            async def astream_events(
                self,
                state: dict,
                config: dict,
                *,
                version: str,
            ):
                yield {
                    "event": "on_tool_end",
                    "name": "query",
                    "data": {
                        "output": ToolMessage(
                            content=json.dumps(
                                {
                                    "choice": "other",
                                    "note": "先补充说明。",
                                },
                                ensure_ascii=False,
                            ),
                            artifact={
                                "question": "下一步要怎么处理？",
                                "firstChoice": "使用推荐方案",
                                "firstChoiceDescription": "按系统推荐的完整方案继续推进。",
                                "secondChoice": "只做后端",
                                "secondChoiceDescription": "只处理后端协议和测试。",
                                "thirdChoice": "暂不处理",
                                "thirdChoiceDescription": "先暂停这次调整。",
                                "internal": "should be hidden",
                            },
                            tool_call_id="call-query",
                            name="query",
                        )
                    },
                }
                yield {
                    "event": "on_chain_end",
                    "data": {"output": {"messages": [AIMessage(content="done")]}},
                }

        _install_agent(client, FakeSupervisorAgent())

        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "prompt": "hello",
                "thread_id": "thread-query-summary",
            },
        )

    assert response.status_code == 200
    assert (
        'event: tool_end\ndata: {"thread_id": "thread-query-summary", "tool_name": "query", '
        '"output": {"question": "下一步要怎么处理？", "choice": "other", "note": "先补充说明。", '
        '"firstChoice": "使用推荐方案", "firstChoiceDescription": "按系统推荐的完整方案继续推进。", '
        '"secondChoice": "只做后端", "secondChoiceDescription": "只处理后端协议和测试。", '
        '"thirdChoice": "暂不处理", "thirdChoiceDescription": "先暂停这次调整。"}}'
        in _payload_text(response)
    )
    assert "should be hidden" not in _payload_text(response)


def test_ai_chat_stream_endpoint_rejects_retry_without_thread_id(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        selection_id = _create_model_selection(client)
        response = client.post(
            "/ai/chat/stream",
            json={
                "selection_id": selection_id,
                "command": {"type": "retry"},
            },
            headers={"Accept-Language": "en-US"},
        )

    assert response.status_code == 422
    assert "thread_id is required" in _payload_text(response)


def test_ai_chat_history_openapi_documents_history_endpoints(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        payload = client.get("/openapi.json").json()

    assert "/ai/chats" in payload["paths"]
    assert "/ai/chats/{thread_id}/history" in payload["paths"]
    assert "delete" in payload["paths"]["/ai/chats/{thread_id}"]
    assert (
        payload["paths"]["/ai/chats"]["get"]["summary"]
        == "List AI conversation history"
    )
    assert (
        payload["paths"]["/ai/chats/{thread_id}"]["delete"]["summary"]
        == "Delete AI conversation history"
    )
    assert (
        payload["paths"]["/ai/chats/{thread_id}/history"]["get"]["summary"]
        == "Get AI conversation history"
    )
    history_message_schema = payload["components"]["schemas"]["AIChatHistoryMessage"]
    assert (
        "provider content blocks"
        in history_message_schema["properties"]["reasoning"]["description"]
    )
    assert "reasoning_duration_ms" in history_message_schema["properties"]
    history_summary_schema = payload["components"]["schemas"]["AIChatHistorySummary"]
    assert "context_compacted" in history_summary_schema["properties"]


def test_base_command_accepts_retry_without_prompt() -> None:
    command: BaseCommand = {"type": "retry"}

    assert command["type"] == "retry"
    assert "prompt" not in command


def test_base_command_accepts_query_choice() -> None:
    command: BaseCommand = {
        "type": "query",
        "choice": "firstChoice",
        "note": "按推荐方案继续。",
    }

    assert command["type"] == "query"
    assert command["choice"] == "firstChoice"
    assert command["note"] == "按推荐方案继续。"


async def test_get_all_tools_builds_exa_tools_from_config() -> None:
    config = Config(exa_api_key="test-exa-key")

    tools = await get_all_tools(config)

    assert [tool.name for tool in tools] == [
        "web_search",
        "web_fetch",
        "find_similar",
        "query",
    ]
