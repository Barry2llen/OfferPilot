import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from exa_py import AsyncExa
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import tool

from agent.agents.jd_analyzer import JdAnalyzerAgent
from agent.mcps import web_search as mcp
from agent.tools import web_search as web
from main import create_app
from schemas.config import Config
from services.chat_history_service import ChatHistoryService
from tests.unit.test_ai_api import _create_model_selection
from tests.unit.test_jd_analyzer_agent import _model_selection
from utils.tool_outputs import summarize_tool_output

URL = "https://example.org/jobs/42"
JD = "Backend engineer. Build Python services."


@pytest.fixture(autouse=True)
def clear_tools():
    web.get_web_search_tools.cache_clear()
    yield
    web.get_web_search_tools.cache_clear()


def test_offline_startup_and_ordinary_chat(temporary_app_config, monkeypatch):
    discover = AsyncMock(side_effect=TimeoutError())
    monkeypatch.setattr(mcp, "get_web_search_mcp_tools", discover)

    class Chat:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            return AIMessage(content="Hello")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Chat())
    with TestClient(create_app(temporary_app_config)) as client:
        assert client.get("/health").status_code == 200
        assert client.get("/resumes").status_code == 200
        response = client.post(
            "/ai/chat",
            json={
                "selection_id": _create_model_selection(client),
                "prompt": "Hi",
                "thread_id": "offline-chat",
            },
        )
        assert response.status_code == 200
        assert "Hello" in response.text
    discover.assert_not_awaited()


@tool
async def web_fetch_exa(urls: list[str], offset: int = 0):
    """Simulate Exa page text blocks."""
    return [{"type": "text", "text": f"URL: {urls[0]}\n\n{JD[offset:]}"}]


@tool
async def web_search_exa(query: str, numResults: int):
    """Simulate Exa search."""
    return f"Title: {query} {numResults}\nURL: {URL}"


def call(tool, **args):
    return tool.ainvoke(
        {"type": "tool_call", "id": "t1", "name": tool.name, "args": args}
    )


async def test_lazy_discovery_failure_recovery_and_concurrent_use(monkeypatch):
    discover = AsyncMock(
        side_effect=[TimeoutError(), [], [web_search_exa, web_fetch_exa]]
    )
    monkeypatch.setattr(mcp, "get_web_search_mcp_tools", discover)
    search, fetch = await web.get_web_search_tools(Config())
    discover.assert_not_awaited()
    for _ in range(2):
        assert (await call(search, query="jobs")).status == "error"
    first, second = await asyncio.gather(
        call(search, query="jobs", num_results=2), call(fetch, urls=[URL])
    )
    assert first.status == second.status == "success"
    assert "jobs 2" in first.content
    assert JD in second.content[0]["text"]
    assert summarize_tool_output("web_fetch", second) == [{"url": URL}]
    assert (await call(search, query="jobs")).status == "success"
    assert discover.await_count == 3


async def test_sdk_partial_out_of_order_uncached_read(monkeypatch):
    urls = [URL, URL + "/bad", URL + "/other", URL + "/missing"]
    request = AsyncMock(
        return_value={
            "results": [
                {"url": urls[2], "text": "Other", "extras": {"links": ["a.pdf", "x"]}},
                {"url": urls[1], "text": "Error page"},
                {"url": URL, "text": JD},
            ],
            "statuses": [
                {
                    "id": urls[1],
                    "status": "error",
                    "error": {"httpStatusCode": 403, "tag": "BLOCKED"},
                },
                {"id": URL, "status": "success"},
            ],
        }
    )
    monkeypatch.setattr(AsyncExa, "async_request", request)
    search, fetch, _ = await web.get_web_search_tools(Config(exa_api_key="test"))
    assert (
        "web_fetch" in search.description and "web_fetch_exa" not in search.description
    )
    result = await call(fetch, urls=urls, link_regex=r"\.pdf$")
    assert request.await_args.args[0] == "/contents"
    assert "maxAgeHours" not in request.await_args.args[1]
    data = json.loads(result.content)
    assert result.status == "success" and data["status"] == "partial"
    assert [item["index"] for item in data["results"]] == [0, 2]
    assert data["results"][1]["extras"]["links"] == ["a.pdf"]
    assert data["failures"] == [
        {"url": urls[1], "error": "fetch_failed", "http_status": 403, "tag": "BLOCKED"},
        {"url": urls[3], "error": "no_content"},
    ]
    summary = [{"url": URL}, {"url": urls[2]}, *data["failures"]]
    assert summarize_tool_output("web_fetch", result) == summary
    assert ChatHistoryService._to_history_message(result).content == summary
    await call(fetch, urls=[URL], livecrawl=True)
    assert request.await_args.args[1]["maxAgeHours"] == 0


@pytest.mark.parametrize(
    "response",
    [
        {"results": [], "statuses": [{"id": URL, "status": "error"}]},
        {"results": [{"url": URL, "text": " "}]},
        httpx.ReadTimeout("offline"),
    ],
)
async def test_sdk_all_failed(monkeypatch, response):
    monkeypatch.setattr(AsyncExa, "async_request", AsyncMock(side_effect=[response]))
    _, fetch, _ = await web.get_web_search_tools(Config(exa_api_key="test"))
    result = await call(fetch, urls=[URL])
    assert result.status == "error"
    assert json.loads(result.content)["status"] == "failed"
    history = ChatHistoryService._to_history_message(result)
    assert history.status == "error" and history.content[0]["url"] == URL
    assert history.content[0]["error"] in ("no_content", "fetch_failed")


@pytest.mark.parametrize("key", [None, "test"])
async def test_url_only_jd_extraction(monkeypatch, key):
    monkeypatch.setattr(
        mcp, "get_web_search_mcp_tools", AsyncMock(return_value=[web_fetch_exa])
    )
    monkeypatch.setattr(
        AsyncExa,
        "async_request",
        AsyncMock(
            return_value={
                "results": [{"url": URL, "text": JD}],
            }
        ),
    )

    class Reader:
        def bind_tools(self, tools):
            self.names = [t.name for t in tools]
            return self

        async def ainvoke(self, messages):
            if isinstance(messages[-1], ToolMessage):
                assert JD in str(messages[-1].content)
                name, args = "mark_jd_extraction_success", {"jd_text": JD}
            else:
                assert URL in str(messages[-1].content)
                name, args = "web_fetch", {"urls": [URL]}
            assert name in self.names
            return AIMessage(
                content="", tool_calls=[{"name": name, "id": name, "args": args}]
            )

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Reader())
    agent = JdAnalyzerAgent(config=Config(exa_api_key=key))
    model = _model_selection(supports_image_input=False)
    prepared = agent._prepare_jd_source_node({"model": model, "source_url": URL})
    result = await agent._model_call_node.ainvoke({**prepared, "model": model})
    parsed = agent._parse_jd_text_node({**prepared, **result})
    assert parsed["jd_text"] == JD and parsed["source_url"] == URL


@pytest.mark.parametrize("name", ["find_similar", "web_fetch"])
def test_sdk_live_event_and_history_share_source_summaries(
    temporary_app_config, monkeypatch, name
):
    config = temporary_app_config.model_copy(update={"exa_api_key": "test"})
    similar = name == "find_similar"
    raw = (
        {"results": [{"url": URL, "title": "Related job", "text": "private body"}]}
        if similar
        else {
            "results": [],
            "statuses": [
                {"id": URL, "status": "error", "error": {"httpStatusCode": 404}}
            ],
        }
    )
    monkeypatch.setattr(AsyncExa, "async_request", AsyncMock(return_value=raw))

    class Chat:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            if isinstance(messages[-1], ToolMessage):
                return AIMessage(content="Done")
            args = {"url": URL} if similar else {"urls": [URL]}
            return AIMessage(
                content="", tool_calls=[{"name": name, "id": "call", "args": args}]
            )

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Chat())
    with TestClient(create_app(config)) as client:
        response = client.post(
            "/ai/chat/stream",
            headers={"Accept-Language": "en-US"},
            json={
                "selection_id": _create_model_selection(client),
                "prompt": "Read",
                "thread_id": "web",
            },
        )
        history = client.get("/ai/chats/web/history").json()["messages"]
    assert "private body" not in response.text
    event = "tool_end" if similar else "tool_error"
    lines = response.text.splitlines()
    data = json.loads(lines[lines.index(f"event: {event}") + 1].removeprefix("data: "))
    result = next(m for m in history if m["role"] == "tool")
    assert result["name"] == data["tool_name"] == name
    assert result["status"] == ("success" if similar else "error")
    assert result["content"] == data["output"]
    if similar:
        assert data["output"] == [{"url": URL, "title": "Related job"}]
    else:
        assert data["output"] == [
            {"url": URL, "error": "fetch_failed", "http_status": 404}
        ]
        assert "web tool failed" in data["detail"]


async def test_similar_urls_keep_their_own_status(monkeypatch):
    urls = [URL, URL + "/"]
    monkeypatch.setattr(
        AsyncExa,
        "async_request",
        AsyncMock(
            return_value={
                "results": [{"url": URL, "text": JD}],
                "statuses": [{"id": urls[1], "status": "error"}],
            }
        ),
    )
    _, fetch, _ = await web.get_web_search_tools(Config(exa_api_key="test"))
    result = await call(fetch, urls=urls)
    assert summarize_tool_output("web_fetch", result) == [
        {"url": URL},
        {"url": urls[1], "error": "fetch_failed"},
    ]
