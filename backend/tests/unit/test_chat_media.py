import asyncio
import base64
import io
import json
import wave
from functools import partial
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, ToolMessage
from PIL import Image

from agent.compaction import ApproximateTokenCounter
from agent.tools.chat_media import media_tools
from agent.tools.chat_media import with_requested_media as project_media
from db.repositories import ChatFileRepository, ChatThreadFileRepository
from main import create_app
from services.chat_file_service import ChatFileService, UploadedChatFile
from tests.unit.test_ai_api import _create_model_selection, _install_agent
from tests.unit.test_context_compaction_integration import selection
from utils.chat_attachment_content import attachment_content
from utils.chat_media import inspect_media, read_media

with_requested_media = partial(project_media, counter=ApproximateTokenCounter())


def recording(seconds=2):
    out = io.BytesIO()
    with wave.open(out, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", ""))
        for index in range(seconds):
            f.writeframes((index + 1).to_bytes(2, "little") * 16000)
    return out.getvalue()


def test_upload_reuse_download_and_rejection(temporary_app_config, monkeypatch):
    states = []

    class Fake:
        async def astream_events(self, state, config, *, version):
            states.append(state)
            yield {
                "event": "on_chain_end",
                "data": {"output": {"messages": [AIMessage(content="done")]}},
            }

    with TestClient(create_app(temporary_app_config)) as client:
        form = {
            "selection_id": str(_create_model_selection(client)),
            "thread_id": "one",
        }
        _install_agent(client, Fake())
        data = recording()
        files = {"files": ("record.WAV", data, "application/octet-stream")}
        monkeypatch.setattr("api.routes.ai.MAX_MEDIA_BYTES", len(data))
        for _ in range(2):
            response = client.post(
                "/ai/chat/stream",
                data=form,
                files=files,
                headers={"Idempotency-Key": "same"},
            )
            assert response.status_code == 200, response.text
        (item,) = client.get("/ai/files").json()
        assert item["media_type"] == "audio/wav"
        assert client.get(item["raw_url"]).content == data
        assert (
            client.get(item["raw_url"], headers={"Range": "bytes=0-3"}).content
            == b"RIFF"
        )
        msg = states[0]["messages"][0]
        layout = attachment_content(msg)
        assert (
            len(msg.content) == 1
            and layout
            and layout.refs[0]["injection_mode"] == "media"
        )
        response = client.post(
            "/ai/chat", json={**form, "thread_id": "two", "file_ids": [item["id"]]}
        )
        assert response.status_code == 200, response.text
        assert client.get("/ai/files").json()[0]["reference_count"] == 2
        assert (
            client.post(
                "/ai/chat", data=form, files={"files": ("bad.mp4", b"bad")}
            ).status_code
            == 422
        )
        broken = client.post(
            "/ai/chat",
            data=form,
            files={"files": ("broken.ogg", b"OggS")},
            headers={"Accept-Language": "en-US"},
        )
        assert broken.status_code == 422
        assert broken.headers["Content-Language"] == "en-US"
        assert broken.json()["detail"] == "Invalid or unsupported audio or video file."
        oversized = client.post(
            "/ai/chat", data=form, files={"files": ("big.wav", data + b"x")}
        )
        assert oversized.status_code == 413 and "512" in oversized.text
        assert len(client.get("/ai/files").json()) == 1


def test_library_text_preview_uses_chat_decoding(temporary_app_config):
    states = []

    class Fake:
        async def astream_events(self, state, config, *, version):
            states.append(state)
            yield {
                "event": "on_chain_end",
                "data": {"output": {"messages": [AIMessage(content="done")]}},
            }

    source = "中文教育背景\r\n职位要求、公司名称、工作内容以及申请截止时间"
    original = source.encode("gbk")
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        model = _create_model_selection(client, model_name="unknown-128k")
        _install_agent(client, Fake())
        response = client.post(
            "/ai/chat",
            data={"selection_id": str(model)},
            files={"files": ("notes.txt", original, "text/plain")},
        )
        assert response.status_code == 200, response.text
        assert source in states[0]["messages"][0].content[1]["text"]
        (item,) = client.get("/ai/files").json()
        preview = client.get(f"/ai/files/{item['id']}/text")
        assert preview.status_code == 200
        assert preview.json() == {"text": source}
        assert client.get(item["raw_url"]).content == original
        operation = app.openapi()["paths"]["/ai/files/{file_id}/text"]["get"]
        assert "application/json" in operation["responses"]["200"]["content"]


@pytest.mark.parametrize("enabled", [True, False])
def test_scoped_read_and_ephemeral_delivery(
    temporary_database_manager, temporary_chat_file_upload_dir, enabled
):
    db = temporary_database_manager
    db.initialize_tables()
    model = selection("test", api_mode="chat_completions")
    capacity = Mock()
    capacity.resolve.return_value.metadata.audio_input = enabled

    def upload(seconds=2):
        with db.session_scope() as session:
            service = ChatFileService(
                ChatFileRepository(session),
                ChatThreadFileRepository(session),
                temporary_chat_file_upload_dir,
            )
            return service.prepare_prompt(
                thread_id="one",
                selection=model,
                prompt="",
                file_ids=[],
                uploaded_files=[
                    UploadedChatFile("a.wav", "audio/wav", recording(seconds))
                ],
            )

    first = upload()
    file_id = first.attachments[0].file_id

    def tools(thread):
        return media_tools(
            db,
            str(temporary_chat_file_upload_dir),
            thread,
            [first.human_message],
            model,
            capacity,
        )

    (tool,) = tools("one")
    queued = upload().attachments[0].file_id
    listed = json.loads(tool.invoke({}))["attachments"]
    assert listed == [{"file_id": file_id, "name": "a.wav", "type": ".wav"}]
    assert "out_of_scope" in tool.invoke({"file_id": queued})
    assert "out_of_scope" in tools("two")[0].invoke({"file_id": file_id})
    assert "invalid_range" in tool.invoke({"file_id": file_id, "start_ms": -1})
    if not enabled:
        assert "unsupported_model" in tool.invoke({"file_id": file_id})
        return
    assert json.loads(tool.invoke({"file_id": file_id}))["end_ms"] == 2000
    long_clip = upload(181)
    (long_tool,) = media_tools(
        db,
        str(temporary_chat_file_upload_dir),
        "one",
        [long_clip.human_message],
        model,
        capacity,
    )
    limit = json.loads(long_tool.invoke({"file_id": long_clip.attachments[0].file_id}))
    assert limit["error"] == "read_limit" and limit["suggested_end_ms"] == 180000
    for second in [1, 0, 1]:
        result = tool.invoke(
            {
                "file_id": file_id,
                "start_ms": second * 1000,
                "end_ms": (second + 1) * 1000,
            }
        )
        assert json.loads(result)["requested"]
        tail = ToolMessage(content=result, name=tool.name, tool_call_id="a")
        projected, used = asyncio.run(with_requested_media([tail], tools("one"), 10000))
        assert used > 140
        estimate, cost = asyncio.run(
            with_requested_media([tail], tools("one"), 10000, estimate_only=True)
        )
        assert estimate == [tail] and cost == used
        denied, _ = asyncio.run(with_requested_media([tail], tools("one"), used - 1))
        assert "context_budget_exhausted" in denied[0].content
        block = projected[-1].content[-1]
        assert isinstance(block, dict)
        data = block["input_audio"]["data"]
        with wave.open(io.BytesIO(base64.b64decode(data))) as wav:
            assert wav.getnframes() == 16000
            assert wav.readframes(1) == (second + 1).to_bytes(2, "little")
        assert data not in result
        assert (
            len(
                asyncio.run(
                    with_requested_media(
                        [tail, AIMessage(content="ok")], tools("one"), 10000
                    )
                )[0]
            )
            == 2
        )
        assert (
            "budget_exhausted"
            in asyncio.run(with_requested_media([tail], tools("one"), 0))[0][0].content
        )
    first.created_file_paths[0].unlink()
    assert "original_missing" in tool.invoke({"file_id": file_id})


def test_image_region(workspace_tmp_dir):
    path = workspace_tmp_dir / "picture.png"
    image = Image.new("RGB", (10, 8), "blue")
    image.putpixel((8, 4), (255, 0, 0))
    image.save(path)
    info = inspect_media(path)
    mime, data = read_media(path, dict(info, region=[8, 4, 1, 1]))
    assert mime == "image/png"
    crop = Image.open(io.BytesIO(data))
    assert crop.size == (1, 1) and crop.getpixel((0, 0)) == (255, 0, 0)


def test_image_region_preserves_palette_transparency(workspace_tmp_dir):
    path = workspace_tmp_dir / "transparent.png"
    image = Image.new("P", (4, 4))
    image.putpalette([0, 0, 0, 0, 0, 0])
    image.putpixel((2, 2), 1)
    image.save(path, transparency=0)
    _, data = read_media(path, dict(inspect_media(path), region=[1, 1, 2, 2]))
    with Image.open(io.BytesIO(data)) as result:
        assert result.mode == "RGBA"
        assert result.getpixel((0, 0)) == (0, 0, 0, 0)
        assert result.getpixel((1, 1)) == (0, 0, 0, 255)


@pytest.mark.parametrize("compaction", [True, False])
async def test_graph_delivers_original_then_only_requested_audio(
    temporary_app_config, monkeypatch, compaction
):
    from langchain_core.messages import HumanMessage

    from services.model_capacity_service import ModelCapacityService

    cfg = temporary_app_config.model_copy(
        update={
            "context_compaction": temporary_app_config.context_compaction.model_copy(
                update={"enabled": compaction}
            )
        }
    )
    app = create_app(cfg)
    model = selection("test", api_mode="chat_completions")
    resolve = ModelCapacityService.resolve

    def audio_capable(self, *args, **kwargs):
        from dataclasses import replace

        result = resolve(self, *args, **kwargs)
        return replace(
            result, metadata=result.metadata.model_copy(update={"audio_input": True})
        )

    monkeypatch.setattr(ModelCapacityService, "resolve", audio_capable)
    requests = []

    class Main:
        def bind_tools(self, tools):
            assert "read_media_attachment" in [t.name for t in tools]
            return self

        async def ainvoke(self, messages):
            requests.append(messages)
            if len(requests) in (1, 3):
                start = 0 if len(requests) == 1 else 1000
                return AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "id": str(start),
                            "name": "read_media_attachment",
                            "args": {
                                "file_id": fid,
                                "start_ms": start,
                                "end_ms": start + 1000,
                            },
                        }
                    ],
                )
            return AIMessage(content="done")

    monkeypatch.setattr("agent.graphs.model_call.load_chat_model", lambda *_: Main())
    with TestClient(app):
        db = app.state.database
        with db.session_scope() as session:
            service = ChatFileService(
                ChatFileRepository(session),
                ChatThreadFileRepository(session),
                cfg.chat_file_upload_dir,
            )
            prepared = service.prepare_prompt(
                thread_id="replay",
                selection=model,
                prompt="review",
                file_ids=[],
                uploaded_files=[UploadedChatFile("a.wav", "audio/wav", recording())],
            )
            fid = prepared.attachments[0].file_id
        for msg in (prepared.human_message, HumanMessage(content="continue")):
            state = await app.state.supervisor_agent.ainvoke(
                {"model": model, "messages": [msg]},
                {"configurable": {"thread_id": "replay"}},
                durability="sync",
            )
            assert "input_audio" not in str(state["messages"])
        assert len(requests) == 4
        assert "input_audio" in str(requests[0])
        assert "input_audio" not in str(requests[2])
        # Explicit reads contain just the requested second, not a second full copy.
        assert all(str(requests[i]).count("'type': 'input_audio'") == 1 for i in (1, 3))
        for i in (1, 3):
            from langchain_openai.chat_models.base import _convert_message_to_dict

            wire = _convert_message_to_dict(requests[i][-1])
            data = wire["content"][-1]["input_audio"]["data"]
            with wave.open(io.BytesIO(base64.b64decode(data))) as wav:
                assert wav.readframes(1) == ((i + 1) // 2).to_bytes(2, "little")


@pytest.mark.parametrize(
    ("suffix", "codec", "options"),
    [("mp4", "libx264", {}), ("webm", "libvpx-vp9", {"live": "1"})],
)
def test_video_interval(
    workspace_tmp_dir,
    temporary_database_manager,
    temporary_chat_file_upload_dir,
    suffix,
    codec,
    options,
):
    from fractions import Fraction

    import av

    path = workspace_tmp_dir / f"scene.{suffix}"
    with av.open(str(path), "w", options=options) as dest:
        video = dest.add_stream(codec, rate=10)
        video.codec_context.width = video.codec_context.height = 32
        for i in range(20):
            frame = av.VideoFrame.from_image(
                Image.new("RGB", (32, 32), "blue" if i < 10 else "red")
            )
            frame.pts = i
            frame.time_base = Fraction(1, 10)
            dest.mux(video.encode(frame))
        dest.mux(video.encode(None))
    if suffix == "webm":
        with av.open(str(path), "r") as source:
            assert source.duration is None and source.streams.video[0].duration is None
    info = inspect_media(path, validate=True)
    assert info["duration_ms"] == 2_000
    for start, color in [(1000, 0), (0, 2)]:
        mime, data = read_media(path, dict(info, start_ms=start, end_ms=start + 900))
        assert mime == "video/mp4"
        with av.open(io.BytesIO(data), "r") as source:
            frames = list(source.decode(video=0))
            assert len(frames) == 9
            assert all(f.to_image().tobytes()[color] > 220 for f in frames)

    from langchain_google_genai.chat_models import _convert_to_parts

    db = temporary_database_manager
    db.initialize_tables()
    model = selection("gemini", provider="google")
    with db.session_scope() as session:
        prepared = ChatFileService(
            ChatFileRepository(session),
            ChatThreadFileRepository(session),
            temporary_chat_file_upload_dir,
        ).prepare_prompt(
            thread_id="video",
            selection=model,
            prompt="",
            file_ids=[],
            uploaded_files=[
                UploadedChatFile(path.name, f"video/{suffix}", path.read_bytes())
            ],
        )
    capacity = Mock()
    capacity.resolve.return_value.metadata.video_input = True
    (tool,) = media_tools(
        db,
        str(temporary_chat_file_upload_dir),
        "video",
        [prepared.human_message],
        model,
        capacity,
    )
    result = tool.invoke(
        {"file_id": prepared.attachments[0].file_id, "start_ms": 1000, "end_ms": 1900}
    )
    msg = ToolMessage(content=result, name=tool.name, tool_call_id="video")
    view, _ = asyncio.run(with_requested_media([msg], [tool], 10000))
    parts = _convert_to_parts(view[-1].content)
    blob = parts[-1].inline_data
    assert blob and blob.mime_type == "video/mp4" and blob.data
    with av.open(io.BytesIO(blob.data), "r") as source:
        frames = list(source.decode(video=0))
        assert len(frames) == 9 and all(
            frame.to_image().tobytes()[0] > 220 for frame in frames
        )


def test_unreadable_ocr_does_not_lose_original(
    temporary_database_manager, temporary_chat_file_upload_dir, monkeypatch
):
    from exceptions import ResumeParsingError

    db = temporary_database_manager
    db.initialize_tables()
    image = io.BytesIO()
    Image.new("RGB", (4, 4), "blue").save(image, "PNG")
    monkeypatch.setattr(
        "services.chat_file_service.extract_ocr_text",
        Mock(side_effect=ResumeParsingError("no OCR")),
    )
    with db.session_scope() as session:
        prepared = ChatFileService(
            ChatFileRepository(session),
            ChatThreadFileRepository(session),
            temporary_chat_file_upload_dir,
        ).prepare_prompt(
            thread_id="images",
            selection=selection("text"),
            prompt="",
            file_ids=[],
            uploaded_files=[
                UploadedChatFile("sample.png", "image/png", image.getvalue())
            ],
        )
    (item,) = prepared.attachments
    assert item.injection_mode == "media"
    capacity = Mock()
    capacity.resolve.return_value.metadata.image_input = True
    (tool,) = media_tools(
        db,
        str(temporary_chat_file_upload_dir),
        "images",
        [prepared.human_message],
        selection("vision", vision=True),
        capacity,
    )
    assert "invalid_range" in tool.invoke(
        {"file_id": item.file_id, "region": [2, 2, 3, 3]}
    )
    result = tool.invoke({"file_id": item.file_id, "region": [2, 2, 2, 2]})
    msg = ToolMessage(content=result, name=tool.name, tool_call_id="read")
    view, _ = asyncio.run(with_requested_media([msg], [tool], 5000))
    block = view[-1].content[-1]
    assert isinstance(block, dict)
    data = base64.b64decode(block["image_url"]["url"].split(",")[1])
    assert Image.open(io.BytesIO(data)).size == (2, 2)


def test_video_interval_inside_a_frame(workspace_tmp_dir):
    import av

    path = workspace_tmp_dir / "slides.mp4"
    with av.open(str(path), "w") as dest:
        video = dest.add_stream("libx264", rate=1)
        video.codec_context.width = video.codec_context.height = 32
        for i, color in enumerate(("blue", "blue", "red", "blue")):
            frame = av.VideoFrame.from_image(Image.new("RGB", (32, 32), color))
            frame.pts = i
            dest.mux(video.encode(frame))
        dest.mux(video.encode(None))
    _, data = read_media(path, dict(inspect_media(path), start_ms=1990, end_ms=2990))
    with av.open(io.BytesIO(data), "r") as src:
        frames = list(src.decode(video=0))
        assert frames[0].to_image().tobytes()[2] > 220
        assert frames[1].time == pytest.approx(0.010)
        assert frames[1].to_image().tobytes()[0] > 220
    for end in (2700, 3300):
        _, data = read_media(path, dict(inspect_media(path), start_ms=2100, end_ms=end))
        with av.open(io.BytesIO(data), "r") as src:
            assert src.duration == pytest.approx((end - 2100) * 1000, abs=1000)
            frames = list(src.decode(video=0))
            assert frames[0].time == 0
            assert frames[0].to_image().tobytes()[0] > 220
            if end > 3000:
                assert frames[-1].time == pytest.approx(0.9)


@pytest.mark.parametrize(("suffix", "rotation"), [("mov", 90), ("mp4", -90)])
def test_video_clip_normalizes_display_rotation(workspace_tmp_dir, suffix, rotation):
    import av

    path = workspace_tmp_dir / f"phone.{suffix}"
    with av.open(str(path), "w") as dest:
        video = dest.add_stream("libx264", rate=2)
        video.codec_context.width = 64
        video.codec_context.height = 32
        video.set_display_rotation(rotation)
        image = Image.new("RGB", (64, 32), "blue")
        image.paste("red", (0, 0, 32, 32))
        for pts in range(3):
            frame = av.VideoFrame.from_image(image)
            frame.pts = pts
            dest.mux(video.encode(frame))
        dest.mux(video.encode(None))

    _, data = read_media(path, dict(inspect_media(path), start_ms=300, end_ms=900))
    top, bottom = (2, 0) if rotation == 90 else (0, 2)
    with av.open(io.BytesIO(data)) as result:
        frames = list(result.decode(video=0))
        assert len(frames) == 2
        for frame in frames:
            assert (frame.width, frame.height, frame.rotation) == (32, 64, 0)
            rgb = frame.to_image().tobytes()
            assert rgb[top] > 220
            assert rgb[-3 + bottom] > 220


def test_reject_undeclared_wav_tail(workspace_tmp_dir):
    path = workspace_tmp_dir / "trailing.wav"
    path.write_bytes(recording() + bytes(4096))
    with pytest.raises(ValueError, match="invalid_media"):
        inspect_media(path, validate=True)
