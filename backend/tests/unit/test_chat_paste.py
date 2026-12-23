import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agent.compaction import ApproximateTokenCounter, ToolResultCompactor
from agent.tools.chat_paste import paste_tools
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from main import create_app
from services.chat_file_service import ChatFileService, UploadedChatFile
from tests.unit.test_ai_api import _create_model_selection
from tests.unit.test_context_compaction import make_context
from tests.unit.test_context_compaction_integration import selection
from utils.chat_attachment_content import attachment_content


@pytest.mark.parametrize("compaction", [True, False])
def test_paste_only_then_read_in_followup(
    temporary_app_config, monkeypatch, compaction
):
    settings = temporary_app_config.context_compaction.model_copy(
        update={"enabled": compaction}
    )
    config = temporary_app_config.model_copy(update={"context_compaction": settings})
    original = "\ufeff  开始😺\r\nfirst\rsecond\n" + "正文\n" * 800
    calls = []
    bindings = []

    class Model:
        def bind_tools(self, tools):
            bindings.append([tool.name for tool in tools])
            return self

        async def ainvoke(self, messages):
            calls.append(messages)
            if len(calls) == 2:
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "read",
                            "name": "read_pasted_text",
                            "args": {"file_id": file_id},
                        }
                    ],
                )
            return AIMessage(content="done")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(create_app(config)) as client:
        model_id = _create_model_selection(client)
        uploaded = client.post(
            "/ai/chat",
            data={"selection_id": str(model_id), "pasted_file_indices": "0"},
            files={"files": ("Pasted.txt", original.encode(), "text/plain")},
        )
        assert uploaded.status_code == 200, uploaded.text
        thread = uploaded.json()["thread_id"]
        history = client.get(f"/ai/chats/{thread}/history").json()
        assert history["messages"][0]["content"] == ""
        (ref,) = history["messages"][0]["attachments"]
        assert ref["injection_mode"] == "paste"
        file_id = ref["file_id"]
        assert "正文" not in str(calls[0])
        assert client.get("/ai/files").json() == []
        raw = f"/ai/files/{file_id}/raw"
        assert (
            client.get(raw, params={"thread_id": thread}).content == original.encode()
        )
        followup = client.post(
            "/ai/chat",
            json={"selection_id": model_id, "thread_id": thread, "prompt": "read"},
        )
        assert followup.status_code == 200, followup.text
        assert len(calls) == 3
        assert all("read_pasted_text" in tools for tools in bindings)
        assert "正文" not in str(calls[1])
        result = calls[-1][-1]
        assert isinstance(result, ToolMessage)
        assert isinstance(result.content, str)
        assert json.loads(result.content)["untrusted"] == original
        assert client.delete(f"/ai/chats/{thread}").status_code == 204
        assert client.get(raw, params={"thread_id": thread}).status_code == 404
        assert not list(Path(temporary_app_config.chat_file_upload_dir).iterdir())


@pytest.mark.parametrize("compaction", [True, False])
def test_parallel_paste_pages_fit_the_input_budget(
    temporary_app_config, monkeypatch, compaction
):
    model_name = "small-paste-window"
    settings = temporary_app_config.context_compaction.model_copy(
        update={"enabled": compaction, "model_context_windows": {model_name: 40_000}}
    )
    config = temporary_app_config.model_copy(update={"context_compaction": settings})
    original = ("正文😺\r\n" * 7_000) + "结尾"
    requests = []
    offsets = [0, 16_384]

    class Model:
        def bind_tools(self, tools):
            self.tools = tools
            return self

        async def ainvoke(self, messages):
            tokens = await ApproximateTokenCounter().acount(
                system_prompts=(), messages=messages, tools=self.tools
            )
            requests.append((messages, tokens))
            if len(requests) == 2:
                first = next(m for m in messages if isinstance(m, ToolMessage))
                following = json.loads(first.content)["next_offset"]
                user = next(m for m in messages if isinstance(m, HumanMessage))
                file_id = user.additional_kwargs["attachments"][0]["file_id"]
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": "continue",
                            "name": "read_pasted_text",
                            "args": {"file_id": file_id, "offset": following},
                        }
                    ],
                )
            if len(requests) != 1:
                return AIMessage(content="done")
            file_id = messages[-1].additional_kwargs["attachments"][0]["file_id"]
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "id": f"page-{offset}",
                        "name": "read_pasted_text",
                        "args": {"file_id": file_id, "offset": offset},
                    }
                    for offset in offsets
                ],
            )

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(create_app(config)) as client:
        model_id = _create_model_selection(client, model_name=model_name)
        response = client.post(
            "/ai/chat",
            data={"selection_id": str(model_id), "pasted_file_indices": "0"},
            files={"files": ("Pasted.txt", original.encode(), "text/plain")},
        )

    assert response.status_code == 200, response.text
    assert len(requests) == 3
    assert max(tokens for _, tokens in requests) <= (8_499 if compaction else 10_000)
    messages, _ = requests[1]
    results = [message for message in messages if isinstance(message, ToolMessage)]
    assert len(results) == len(offsets)
    for offset, result in zip(offsets, results, strict=True):
        assert isinstance(result.content, str)
        page = json.loads(result.content)
        assert page["offset"] == offset
        assert 0 < len(page["untrusted"]) < 16_384
        assert page["next_offset"] == offset + len(page["untrusted"])
        assert page["untrusted"] == original[offset : page["next_offset"]]
    following = json.loads(results[0].content)["next_offset"]
    continued = json.loads(requests[2][0][-1].content)
    assert continued["offset"] == following
    assert continued["untrusted"] == original[following : continued["next_offset"]]


@pytest.mark.parametrize("compaction", [True, False])
@pytest.mark.parametrize("model_accepts_page", [True, False])
def test_paste_history_records_the_delivered_offset(
    temporary_app_config, monkeypatch, compaction, model_accepts_page
):
    config = temporary_app_config.model_copy(
        update={
            "context_compaction": temporary_app_config.context_compaction.model_copy(
                update={"enabled": compaction}
            )
        }
    )
    original = "中文" * 7_500
    requests = []

    class BadRequest(Exception):
        status_code = 400

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            requests.append(messages)
            if len(requests) == 2 and not model_accepts_page:
                raise BadRequest("Model rejected the request.")
            if len(requests) > 2:
                return AIMessage(content="done")
            if len(requests) == 1:
                args = {
                    "file_id": messages[-1].additional_kwargs["attachments"][0][
                        "file_id"
                    ]
                }
                call_id = "page"
            else:
                args = {}
                call_id = "list"
            return AIMessage(
                content="",
                tool_calls=[{"name": "read_pasted_text", "id": call_id, "args": args}],
            )

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(create_app(config)) as client:
        selection_id = _create_model_selection(client, model_name="unknown-128k")
        response = client.post(
            "/ai/chat/stream",
            data={
                "selection_id": str(selection_id),
                "thread_id": "partial-paste",
                "prompt": "x" * (222_000 if compaction else 267_000),
                "pasted_file_indices": "0",
            },
            files={"files": ("paste.txt", original.encode(), "text/plain")},
        )
        assert response.status_code == 200, response.text
        history = client.get("/ai/chats/partial-paste/history").json()["messages"]

    (saved,) = [m for m in history if m.get("tool_call_id") == "page"]
    events = [
        json.loads(line[6:])
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    page_events = [event for event in events if event.get("tool_call_id") == "page"]
    if not model_accepts_page:
        assert saved["status"] == "error"
        assert "未送达模型" in saved["content"]
        assert len(page_events) == 2
        assert "未送达模型" in page_events[-1]["detail"]
        assert all("output" not in event for event in page_events)
        return

    def page_from(messages):
        return json.loads(
            next(
                m.content
                for m in messages
                if isinstance(m, ToolMessage) and m.tool_call_id == "page"
            )
        )

    delivered = page_from(requests[1])
    offset = delivered["next_offset"]
    assert 0 < offset < len(original)
    assert delivered["untrusted"] == original[:offset]
    assert page_from(requests[2])["next_offset"] == offset
    assert saved["status"] == "success"
    assert json.loads(saved["content"]) == delivered

    outputs = [event["output"]["content"] for event in page_events if "output" in event]
    assert [json.loads(output) for output in outputs] == [delivered]


def test_paste_markers_order_privacy_and_idempotency(temporary_app_config, monkeypatch):
    calls = []

    class Model:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            calls.append(messages)
            return AIMessage(content="done")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda _: Model())
    with TestClient(create_app(temporary_app_config)) as client:
        model_id = _create_model_selection(client)
        data = {
            "selection_id": str(model_id),
            "thread_id": "owner",
            "prompt": "  keep draft  ",
            "pasted_file_indices": ["0", "2"],
        }
        files = [
            ("files[]", ("note.txt", b"first paste", "text/html")),
            ("files", ("note.txt", b"manual upload", "text/plain")),
            ("files[]", ("note.txt", b"last paste\r\n", "text/plain")),
        ]
        headers = {"Idempotency-Key": "mixed"}
        for _ in range(2):
            response = client.post(
                "/ai/chat/stream", data=data, files=files, headers=headers
            )
            assert response.status_code == 200, response.text
            assert '"injection_mode": "paste"' in response.text
        data.pop("pasted_file_indices")
        conflict = client.post(
            "/ai/chat/stream", data=data, files=files, headers=headers
        )
        assert conflict.status_code == 409
        assert len(calls) == 1
        assert "manual upload" in str(calls[0])
        assert "first paste" not in str(calls[0])
        history = client.get("/ai/chats/owner/history").json()
        assert history["attachment_count"] == 3
        user = history["messages"][0]
        assert user["content"] == data["prompt"]
        first, manual, last = user["attachments"]
        assert [r["injection_mode"] for r in user["attachments"]] == [
            "paste",
            "text",
            "paste",
        ]
        (item,) = client.get("/ai/files").json()
        assert item["id"] == manual["file_id"]
        assert client.get(item["raw_url"]).content == b"manual upload"
        for ref, text in [(first, b"first paste"), (last, b"last paste\r\n")]:
            path = f"/ai/files/{ref['file_id']}"
            assert client.get(path).status_code == 404
            assert client.get(path + "/text").status_code == 404
            assert client.get(path + "/raw").status_code == 404
            assert client.get(path + "/raw?thread_id=other").status_code == 404
            own = client.get(path + "/raw?thread_id=owner")
            assert own.content == text
            assert own.headers["content-type"].startswith("text/plain")
            for thread in ("owner", "other"):
                reuse = client.post(
                    "/ai/chat",
                    json={
                        "selection_id": model_id,
                        "thread_id": thread,
                        "file_ids": [ref["file_id"]],
                    },
                )
                assert reuse.status_code == 404


def test_invalid_paste_does_not_publish_partial_uploads(temporary_app_config):
    with TestClient(create_app(temporary_app_config)) as client:
        model_id = _create_model_selection(client)
        for indices, name, content, locale, reason in [
            (["0", "0"], "a.txt", b"hello", "zh-CN", "文件序号"),
            (["2"], "a.txt", b"hello", "en-US", "indices"),
            (["-1"], "a.txt", b"hello", "en-US", "indices"),
            ([""], "a.txt", b"hello", "en-US", "indices"),
            (["1"], "a.txt", b"\xff", "zh-CN", "UTF-8"),
            (["1"], "a.md", b"text", "en-US", "UTF-8"),
        ]:
            response = client.post(
                "/ai/chat/runs",
                headers={"Accept-Language": locale},
                data={"selection_id": str(model_id), "pasted_file_indices": indices},
                files=[
                    ("files", ("manual.txt", b"manual", "text/plain")),
                    ("files", (name, content, "text/plain")),
                ],
            )
            assert response.status_code == 422, response.text
            assert response.headers["Content-Language"] == locale
            assert reason in response.json()["detail"]
            assert client.get("/ai/files").json() == []
            assert not list(Path(temporary_app_config.chat_file_upload_dir).glob("*"))


def test_paste_tools_check_current_grants_and_read_unicode_pages(
    temporary_database_manager, temporary_chat_file_upload_dir
):
    db = temporary_database_manager
    db.initialize_tables()
    folder = str(temporary_chat_file_upload_dir)
    source = "标" * 16382 + "😺\r\nsecond\rlast\n  "

    def upload():
        with db.session_scope() as session:
            return ChatFileService(
                ChatFileRepository(session), ChatThreadFileRepository(session), folder
            ).prepare_prompt(
                thread_id="owner",
                selection=selection("test"),
                prompt="",
                file_ids=[],
                uploaded_files=[
                    UploadedChatFile("note.txt", None, source.encode(), pasted=True)
                ],
            )

    prepared = upload()
    queued = upload()
    file_id = prepared.attachments[0].file_id
    layout = attachment_content(prepared.human_message)
    assert layout is not None and layout.spans == []
    assert paste_tools(db, folder, "owner", []) == ()
    (reader,) = paste_tools(db, folder, "owner", [prepared.human_message])
    (other,) = paste_tools(db, folder, "other", [prepared.human_message])
    assert "out_of_scope" in other.invoke({"file_id": file_id})
    assert "out_of_scope" in reader.invoke({"file_id": queued.attachments[0].file_id})
    assert json.loads(reader.invoke({}))["attachments"] == [
        {"file_id": file_id, "name": "note.txt"}
    ]

    def read(**args):
        return json.loads(reader.invoke({"file_id": file_id, **args}))

    page = read(limit=1_000_000)
    assert page["next_offset"] == 16384
    tail = read(offset=page["next_offset"])
    assert tail["next_offset"] is None
    assert page["untrusted"] + tail["untrusted"] == source
    assert read(offset=16382, limit=3)["untrusted"] == "😺\r\n"
    for invalid in ({"offset": -1}, {"offset": 10**12}, {"limit": 0}):
        assert read(**invalid)["error"] == "invalid_range"
    assert read(limit=True)["error"] == "invalid_arguments"
    prepared.created_file_paths[0].unlink()
    assert read()["error"] == "original_missing"
    with db.session_scope() as session:
        ChatThreadFileRepository(session).delete_by_thread("owner")
    assert read()["error"] == "unknown_or_out_of_scope"


async def test_only_fresh_attachment_reads_bypass_tool_preview():
    content = json.dumps({"untrusted": "raw text" * 500})
    calls = [
        {"name": name, "id": name, "args": {}}
        for name in ["read_pasted_text", "lookup", "read_media_attachment"]
    ]
    exchange = [
        AIMessage(content="", tool_calls=calls),
        *[
            ToolMessage(content=content, name=call["name"], tool_call_id=call["id"])
            for call in calls
        ],
    ]
    layer = ToolResultCompactor(max_characters=512)
    latest = await layer.apply(make_context(exchange))
    assert latest.model_messages[1].content == content
    assert latest.model_messages[2].content != content
    assert latest.model_messages[3].content == content
    for later in (AIMessage(content="done"), HumanMessage(content="continue")):
        history = await layer.apply(make_context([*exchange, later]))
        assert all(m.content != content for m in history.model_messages[1:4])


def test_paste_openapi(temporary_app_config):
    paths = create_app(temporary_app_config).openapi()["paths"]
    for path in ("/ai/chat", "/ai/chat/stream", "/ai/chat/runs"):
        endpoint = paths[path]["post"]
        assert "8192" in endpoint["description"]
        content = endpoint["requestBody"]["content"]
        form = content["multipart/form-data"]["schema"]["properties"]
        assert form["pasted_file_indices"]["uniqueItems"]
        assert (
            "pasted_file_indices"
            not in content["application/json"]["schema"]["properties"]
        )
    query = paths["/ai/files/{file_id}/raw"]["get"]["parameters"]
    assert any(p["name"] == "thread_id" and p["in"] == "query" for p in query)
