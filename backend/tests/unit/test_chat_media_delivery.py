"""Exercise the real submission, checkpoint, graph, retry and history paths offline."""

import io

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from PIL import Image

from agent.graphs.media_input import input_kinds
from main import create_app
from tests.unit.test_ai_api import _create_model_selection
from tests.unit.test_chat_media import recording
from tests.unit.test_context_compaction_integration import _read_selected_model


class BadRequest(Exception):
    status_code = 400


class Capture:
    def __init__(self, *failures):
        self.failures = list(failures)
        self.requests = []
        self.loads = []

    def load(self, model):
        self.loads.append(model.model_name)
        return self

    def bind_tools(self, tools):
        return self

    async def ainvoke(self, messages):
        self.requests.append(messages)
        if self.failures:
            raise self.failures.pop(0)
        return AIMessage(content="Read.")


def picture():
    out = io.BytesIO()
    Image.new("RGB", (4, 7), "blue").save(out, "PNG")
    return out.getvalue()


def uploads():
    return [
        ("files", ("one.png", picture(), "image/png")),
        ("files", ("two.wav", recording(1), "audio/wav")),
    ]


@pytest.mark.parametrize("path", ["/ai/chat", "/ai/chat/stream"])
def test_unknown_rejection_downgrades_one_modality_and_keeps_one_turn(
    temporary_app_config, monkeypatch, path
):
    capture = Capture(BadRequest("This model does not support audio input."))
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", capture.load)
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        mid = _create_model_selection(client, model_name="alias-32")
        form = {
            "selection_id": str(mid),
            "prompt": "  原文\n  test",
            "thread_id": "retry",
        }
        for _ in range(2):
            response = client.post(
                path, data=form, files=uploads(), headers={"Idempotency-Key": "single"}
            )
            assert response.status_code == 200 and "Read." in response.text
        assert capture.loads == ["alias-32"]
        assert list(map(input_kinds, capture.requests)) == [
            {"audio", "image"},
            {"image"},
        ]
        assert len(client.get("/ai/files").json()) == 2
        history = client.get("/ai/chats/retry/history").json()["messages"]
        assert len(history) == 2
        refs = history[0]["attachments"]
        assert [a["original_filename"] for a in refs] == ["one.png", "two.wav"]
        assert history[0]["content"] == form["prompt"]
        for sent in capture.requests:
            (user,) = [m for m in sent if isinstance(m, HumanMessage)]
            assert isinstance(user.content, list) and isinstance(user.content[0], dict)
            assert user.content[0]["text"].startswith(form["prompt"])
            assert all(ref["file_id"] in str(user.content) for ref in refs)
        for attachment, (_, (_, original, _)) in zip(refs, uploads(), strict=True):
            assert (
                client.get(f"/ai/files/{attachment['file_id']}/raw").content == original
            )
        metadata = client.get("/model-selections").json()[0]["metadata"]
        assert metadata["audio_input"] is False and metadata["image_input"] is True
        result = client.post(
            "/ai/chat",
            json={
                "selection_id": mid,
                "thread_id": "reuse",
                "file_ids": [r["file_id"] for r in refs],
            },
        )
        assert result.status_code == 200, result.text
        assert input_kinds(capture.requests[-1]) == {"image"}
        assert len(capture.requests) == 3


@pytest.mark.parametrize("compaction", [False, True])
def test_resume_switch_model_rechecks_native_images(
    temporary_app_config, monkeypatch, compaction
):
    temporary_app_config = temporary_app_config.model_copy(
        update={
            "context_compaction": temporary_app_config.context_compaction.model_copy(
                update={"enabled": compaction}
            )
        }
    )
    capture = Capture()
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", capture.load)
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        unknown = _create_model_selection(client, model_name="alias-32")
        text = _create_model_selection(
            client,
            provider_name="other",
            model_name="alias-32",
            supports_image_input=True,
        )
        capacity = app.state.context_budget_policy.capacity_service
        capacity.observe_media(
            _read_selected_model(app.state.database, text), {"image"}, supported=False
        )
        form = {"thread_id": "switch", "selection_id": str(text)}
        response = client.post(
            "/ai/chat",
            data=form,
            files=[
                *uploads()[:1],
                ("files", ("detail.txt", b"reference " * 160, "text/plain")),
            ],
        )
        assert response.status_code == 200, response.text
        for mid in (unknown, text, unknown):
            result = client.post(
                "/ai/chat", json={**form, "selection_id": mid, "prompt": "继续"}
            )
            assert result.status_code == 200, result.text
        assert list(map(input_kinds, capture.requests)) == [
            set(),
            {"image"},
            set(),
            {"image"},
        ]
        assert all("one.png" in str(batch) for batch in capture.requests)
        history = client.get("/ai/chats/switch/history").json()
        assert "base64" not in str(history)
        assert history["messages"][0]["attachments"][0]["injection_mode"] == "media"


@pytest.mark.parametrize(
    "files, expected",
    [
        (uploads()[:1] * 4, 4),
        (uploads()[:1] * 4 + uploads()[1:], 0),
        (uploads()[:1] + [("files", ("long.wav", recording(155), "audio/wav"))], 0),
        (uploads(), 1),
    ],
    ids=[
        "exact-limit",
        "unsupported-counted",
        "unsupported-token-limit",
        "supported-only",
    ],
)
def test_batch_checks_include_unsupported_inputs(
    temporary_app_config, monkeypatch, files, expected
):
    capture = Capture()
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", capture.load)
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        mid = _create_model_selection(client, model_name="alias-32")
        app.state.context_budget_policy.capacity_service.observe_media(
            _read_selected_model(app.state.database, mid), {"audio"}, supported=False
        )
        response = client.post(
            "/ai/chat",
            data={
                "selection_id": str(mid),
                "prompt": "Review",
                "thread_id": "batch",
            },
            files=files,
        )
        assert response.status_code == 200, response.text
        (sent,) = capture.requests
        user = sent[-1]
        assert len(user.additional_kwargs["attachments"]) == len(files)
        assert len(client.get("/ai/files").json()) == len(files)
        assert sum(block["type"] == "image_url" for block in user.content) == expected
        assert "input_audio" not in str(user)
        assert user.content[0]["text"].startswith("Review")


@pytest.mark.parametrize("retry", [True, False])
def test_visible_error_no_ambiguous_negative_cache(
    temporary_app_config, monkeypatch, retry
):
    failures = [BadRequest("This model does not support audio input.")] if retry else []
    capture = Capture(*failures, BadRequest("Invalid image encoding."))
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", capture.load)
    with TestClient(create_app(temporary_app_config)) as client:
        mid = _create_model_selection(client, model_name="alias-32")
        response = client.post(
            "/ai/chat",
            data={"selection_id": str(mid), "thread_id": "error"},
            files=uploads(),
        )
        assert (
            response.status_code == 502 and "Invalid image encoding." in response.text
        )
        assert len(capture.requests) == (2 if retry else 1)
        metadata = client.get("/model-selections").json()[0]["metadata"]
        assert metadata["image_input"] is None
        assert metadata["audio_input"] is (False if retry else None)
        assert len(client.get("/ai/files").json()) == 2


def test_second_modality_rejection_is_recorded_without_third_request(
    temporary_app_config, monkeypatch
):
    capture = Capture(
        BadRequest("This model does not support audio input."),
        BadRequest("This model does not support image input."),
    )
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", capture.load)
    with TestClient(create_app(temporary_app_config)) as client:
        mid = _create_model_selection(client, model_name="alias-32")
        response = client.post(
            "/ai/chat", data={"selection_id": str(mid)}, files=uploads()
        )
        assert response.status_code == 502
        assert "does not support image input" in response.text
        assert len(capture.requests) == 2
        metadata = client.get("/model-selections").json()[0]["metadata"]
        assert metadata["audio_input"] is False and metadata["image_input"] is False


def test_partial_library_reuse_does_not_send_the_same_image_twice(
    temporary_app_config, monkeypatch
):
    capture = Capture()
    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", capture.load)
    with TestClient(create_app(temporary_app_config)) as client:
        mid = _create_model_selection(client, model_name="alias-32")
        form = {"selection_id": str(mid), "thread_id": "reuse-one"}
        response = client.post(
            "/ai/chat",
            data=form,
            files=[*uploads()[:1], ("files", ("second.png", picture(), "image/png"))],
        )
        assert response.status_code == 200
        item = client.get("/ai/files").json()[0]
        response = client.post("/ai/chat", json={**form, "file_ids": [item["id"]]})
        assert response.status_code == 200
        assert len(capture.requests) == 2
        assert str(capture.requests[-1]).count("data:image/png;base64,") == 2


def test_chat_completions_sse_retries_on_explicit_wire_rejection(
    temporary_app_config, monkeypatch
):
    import json

    import httpx

    requests = []

    async def send(self, request):
        if request.method == "GET":
            return httpx.Response(503, request=request)
        assert request.url.path == "/v1/chat/completions"
        body = json.loads(request.content)
        requests.append(body)
        if len(requests) == 1:
            return httpx.Response(
                400,
                request=request,
                json={
                    "error": {
                        "type": "invalid_request_error",
                        "message": "This model does not support 'input_audio'.",
                    }
                },
            )
        result = {
            "id": "chatcmpl-local",
            "created": 123,
            "model": "my/alias",
            "object": "chat.completion.chunk",
            "choices": [
                {
                    "index": 0,
                    "delta": {"role": "assistant", "content": "Delivered."},
                    "finish_reason": "stop",
                }
            ],
        }
        return httpx.Response(
            200,
            request=request,
            headers={"content-type": "text/event-stream"},
            content=f"data: {json.dumps(result)}\n\ndata: [DONE]\n\n".encode(),
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with TestClient(create_app(temporary_app_config)) as client:
        response = client.post(
            "/model-providers",
            json={
                "provider": "OpenAI Compatible",
                "name": "wire",
                "base_url": "https://gateway.invalid/v1",
                "api_key": "offline",
            },
        )
        assert response.status_code == 200
        mid = client.post(
            "/model-selections",
            json={
                "provider_name": "wire",
                "model_name": "my/alias",
                "api_mode": "chat_completions",
            },
        ).json()["id"]
        response = client.post(
            "/ai/chat/stream",
            data={"selection_id": str(mid), "prompt": "hello", "thread_id": "wire"},
            files=uploads(),
        )
        assert "Delivered." in response.text and "event: error" not in response.text
        assert [body["model"] for body in requests] == ["my/alias"] * 2
        assert all(body["stream"] for body in requests)
        first, retry = [body["messages"][-1]["content"] for body in requests]
        assert [block["type"] for block in first if block["type"] != "text"] == [
            "image_url",
            "input_audio",
        ]
        assert [block["type"] for block in retry if block["type"] != "text"] == [
            "image_url"
        ]
        assert first[0] == retry[0] and first[0]["text"].startswith("hello")
