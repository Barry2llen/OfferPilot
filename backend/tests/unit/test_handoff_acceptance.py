"""OfferPilot 上下文压缩验收，基于 04835d1。

放入 backend/tests/unit/ 后，从 backend 目录运行
    uv run --frozen pytest -q --tb=short tests/unit/test_handoff_acceptance.py

使用仓库现有的临时 SQLite、真实 Supervisor 与本地模型替身，无须 API 密钥。
仅验收当前版本创建的会话。目标为 6 项全部通过。
04835d1 上 new_upload 和 different 两项失败。
"""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, BaseMessage

from db.repositories import ChatFileRepository, ChatThreadFileRepository
from main import create_app
from schemas.config import Config
from services.chat_file_service import ChatFileService, UploadedChatFile
from tests.handoff_fixture import xml_reply
from tests.unit.test_context_compaction_integration import (
    _read_selected_model,
    _save_capacity_models,
)
from tests.unit.test_context_retrieval import call


def _seed_thread(app: FastAPI, config: Config, model_id: int, thread_id: str) -> str:
    """写入一次真实附件上传，并核对数据库中的授权与文件记录。"""
    database = app.state.database
    selection = _read_selected_model(database, model_id)
    with database.session_scope() as session:
        service = ChatFileService(
            ChatFileRepository(session),
            ChatThreadFileRepository(session),
            config.chat_file_upload_dir,
        )
        prepared = service.prepare_prompt(
            thread_id=thread_id,
            selection=selection,
            prompt="请摘录原文。",
            file_ids=[],
            uploaded_files=[
                UploadedChatFile("notes.txt", "text/plain", b"XP47 notes " * 200)
            ],
        )
        human = prepared.human_message
        file_id = prepared.attachments[0].file_id
    with database.session_scope() as session:
        grant = ChatThreadFileRepository(session).get(thread_id, file_id)
        assert grant is not None and grant.injection_mode == "text"
        assert ChatFileRepository(session).get_by_id(file_id) is not None
    app.state.supervisor_agent.update_state(
        {"configurable": {"thread_id": thread_id}},
        {"messages": [human, AIMessage(content="已收到" * 2100)]},
        as_node="model_call",
    )
    return file_id


class _Model:
    def __init__(
        self, *, kinds: tuple[str, ...] = (), barrier: tuple[Event, Event] | None = None
    ) -> None:
        self.calls: list[list[BaseMessage]] = []
        self.kinds = kinds
        self.barrier = barrier

    def bind_tools(self, tools: Any) -> "_Model":
        return self

    async def ainvoke(self, messages: list[BaseMessage], **kwargs: Any) -> AIMessage:
        step = len(self.calls)
        self.calls.append(messages)
        if self.barrier and step == 0:
            started, release = self.barrier
            started.set()
            assert await asyncio.to_thread(release.wait, 20), "等待并发操作超时"
        if step < len(self.kinds):
            return call("list_context_sources", step, kind=self.kinds[step])
        return AIMessage(content=xml_reply(messages) if kwargs else "已完成。")


def _install_models(
    monkeypatch: pytest.MonkeyPatch,
    *,
    kinds: tuple[str, ...] = (),
    barrier: tuple[Event, Event] | None = None,
) -> tuple[_Model, _Model]:
    main = _Model(kinds=kinds)
    summary = _Model(barrier=barrier)
    monkeypatch.setattr(
        "agent.graphs.model_call.load_chat_model", lambda *a, **kw: main
    )
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model", lambda *a, **kw: summary
    )
    return main, summary


def test_current_attachment_survives_manual_compaction(
    temporary_app_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    main, summary = _install_models(monkeypatch)
    app = create_app(temporary_app_config)
    thread_id = "current-attachment"
    with TestClient(app) as client:
        model_id, _ = _save_capacity_models(client, 48000, 80000)
        file_id = _seed_thread(app, temporary_app_config, model_id, thread_id)
        url = f"/ai/chats/{thread_id}"
        history = client.get(f"{url}/history")
        assert history.status_code == 200 and file_id in history.text
        body = {"selection_id": model_id}
        estimate = client.post(f"{url}/context", json=body)
        compact = client.post(f"{url}/compact", json=body)
        assert not main.calls
        chat = client.post(
            "/ai/chat", json={**body, "thread_id": thread_id, "prompt": "继续"}
        )
        responses = (estimate, compact, chat)
        assert [r.status_code for r in responses] == [200, 200, 200], [
            r.text for r in responses if r.status_code != 200
        ]
        assert len(main.calls) == 1
        assert compact.json()["changed"] and len(summary.calls) == 1


@pytest.mark.parametrize("change", ["plain", "new_upload", "revoked"])
def test_file_grants_during_auto_compaction(
    temporary_app_config: Config, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """新排队的文件应留给下一轮。当前文件失去授权时必须拦截。"""
    started, release = Event(), Event()
    main, summary = _install_models(monkeypatch, barrier=(started, release))
    app = create_app(temporary_app_config)
    thread_id = "admission"
    with TestClient(app) as client, ThreadPoolExecutor(1) as pool:
        model_id, _ = _save_capacity_models(client, 36500, 80000)
        file_id = _seed_thread(app, temporary_app_config, model_id, thread_id)
        body = {"selection_id": model_id, "thread_id": thread_id}
        pending = pool.submit(
            client.post, "/ai/chat", json={**body, "prompt": "请继续处理。" * 10}
        )
        try:
            assert started.wait(12), "第一轮没有进入自动压缩"
            if change == "revoked":
                with app.state.database.session_scope() as session:
                    assert ChatThreadFileRepository(session).delete_by_thread(
                        thread_id
                    ) == [file_id]
            else:
                second = {**body, "prompt": "另一个问题"}
                if change == "new_upload":
                    queued = client.post(
                        "/ai/chat/runs",
                        data=second,
                        files={"files": ("more.txt", b"unrelated", "text/plain")},
                    )
                else:
                    queued = client.post("/ai/chat/runs", json=second)
                assert queued.status_code == 202, queued.text
                assert queued.json()["status"] == "queued"
        finally:
            release.set()
        response = pending.result(timeout=20)
        assert summary.calls
        if change == "revoked":
            assert response.status_code == 502, response.text
            assert not main.calls
            state = app.state.supervisor_agent.get_state(
                {"configurable": {"thread_id": thread_id}}
            )
            assert not (state.values.get("context_compaction") or {}).get("revision")
        else:
            assert response.status_code == 200, response.text
            assert main.calls and "more.txt" not in str(main.calls[0])


@pytest.mark.parametrize(
    "kinds",
    [("file", "attachment", "jd"), ("file",) * 3],
    ids=["different", "repeated"],
)
def test_empty_lookup_progress(
    temporary_app_config: Config,
    monkeypatch: pytest.MonkeyPatch,
    kinds: tuple[str, ...],
) -> None:
    main, summary = _install_models(monkeypatch, kinds=kinds)
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        model_id, _ = _save_capacity_models(client, 48000, 80000)
        response = client.post(
            "/ai/chat",
            json={
                "selection_id": model_id,
                "thread_id": "lookups",
                "prompt": "分别查找图片、文本附件、职位资料，没有就直说。",
            },
        )
        assert not summary.calls
        if len(set(kinds)) == 3:
            assert response.status_code == 200, response.text
            assert len(main.calls) == 4
        else:
            assert response.status_code == 502, response.text
            assert len(main.calls) == 3 and "回查" in response.text
