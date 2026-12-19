"""OfferPilot 回查参数回归测试。使用真实 Supervisor、临时 SQLite 和受控模型。

放入 backend/tests/unit/ 后，从 backend 目录运行
    uv run --frozen pytest -q --tb=short tests/unit/test_retrieval_defaults.py

仅省略或补全工具的默认参数时，连续三次读取同一页应触发防循环。
不同关键词即使全都没有匹配，也应允许继续搜索。最多模拟 12 次读取。
"""

import json
from typing import Any, Self

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, BaseMessage, ToolMessage

from main import create_app
from schemas.config import Config
from tests.unit.test_context_compaction_integration import _save_capacity_models
from tests.unit.test_context_retrieval import call


@pytest.mark.parametrize(
    "case", ["identical", "equivalent_defaults", "different_keywords"]
)
def test_read_context_source_effective_args(
    temporary_app_config: Config, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    prompt = "请检查这条原文的内容。"

    class Reader:
        def __init__(self) -> None:
            self.step = 0
            self.ref = ""

        def bind_tools(self, tools: Any) -> Self:
            return self

        async def ainvoke(
            self, messages: list[BaseMessage], **kwargs: Any
        ) -> AIMessage:
            step = self.step
            self.step += 1
            if step == 0:
                return call("list_context_sources", "init", kind="user")
            if step == 1:
                page = messages[-1].content
                assert isinstance(page, str)
                self.ref = json.loads(page)["items"][0]["ref"]
            if step > 12:
                return AIMessage(content="已完成。")

            args: dict[str, Any] = {}
            if case == "equivalent_defaults":
                # 第 1 次省略可选参数，第 2 次只传 offset=0，第 3 次只传 limit=2000。
                defaults = [
                    ("offset", 0),
                    ("limit", 2000),
                    ("field", ""),
                    ("keyword", ""),
                ]
                args = {
                    key: value
                    for bit, (key, value) in enumerate(defaults)
                    if (step - 1) & (1 << bit)
                }
            elif case == "different_keywords":
                args = {"keyword": f"absent-{step}"}
            return call("read_context_source", step, ref=self.ref, **args)

    reader = Reader()
    monkeypatch.setattr(
        "agent.graphs.model_call.load_chat_model", lambda *a, **kw: reader
    )
    monkeypatch.setattr(
        "agent.compaction.layers.auto.load_chat_model",
        lambda *a, **kw: pytest.fail("短历史不应触发摘要模型"),
    )
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        selection, _ = _save_capacity_models(client, 80000, 80000)
        response = client.post(
            "/ai/chat",
            json={"thread_id": case, "prompt": prompt, "selection_id": selection},
        )
        state = app.state.supervisor_agent.get_state(
            {"configurable": {"thread_id": case}}
        )
        pages = [
            msg.content
            for msg in state.values["messages"]
            if isinstance(msg, ToolMessage) and msg.name == "read_context_source"
        ]
        assert pages and all(p == pages[0] for p in pages)
        assert isinstance(pages[0], str)
        result = json.loads(pages[0])
        if case == "different_keywords":
            assert result == {"error": "no_match"}
            assert response.status_code == 200 and len(pages) == 12
        else:
            assert result["untrusted"] == prompt and result["offset"] == 0
            assert len(pages) == 3, f"同一页已经读取 {len(pages)} 次，预期第 3 次后停止"
            assert response.status_code == 502 and "回查" in response.text
