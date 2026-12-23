from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from agent.tools.analysis import get_analysis_tools
from db.models import Base, ModelMediaObservationORM, ModelProviderORM
from db.repositories import ModelSelectionRepository
from main import create_app
from schemas.config import Config
from schemas.config.base import ContextCompactionConfig
from schemas.job_description import JobDescriptionEx
from schemas.model_provider import ModelProvider
from schemas.model_selection import ModelSelection
from services.media_capabilities import media_protocol, record_rejection, record_success
from services.model_capacity_service import ModelCapacityService
from services.model_selection_service import ModelSelectionService
from tests.unit.test_analysis_tools import _invoke
from tests.unit.test_job_description_api import _create_model_selection, _sse_payload


class ProviderError(Exception):
    def __init__(self, message: str, *, status: int = 400, code: str | None = None):
        super().__init__(message)
        self.status_code = status
        self.body = {"error": {"message": message, "code": code}}


def _model() -> ModelSelection:
    return ModelSelection(
        provider=ModelProvider(
            name="gateway",
            provider="OpenAI Compatible",
            base_url="https://example.invalid/v1",
        ),
        model_name="id-prefix/My-Model",
        supports_image_input=False,
    )


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (ProviderError("This model does not support image input."), {"image"}),
        (ProviderError("This model doesn't accept images."), {"image"}),
        (ProviderError("This model does not support 'image_url'."), {"image"}),
        (
            ProviderError("This model does not support audio and video inputs."),
            {"audio", "video"},
        ),
        (
            ProviderError("Unsupported input modalities: ['audio', 'image']."),
            {"audio", "image"},
        ),
        (ProviderError("Unsupported input modality: VIDEO."), {"video"}),
        (
            ProviderError(
                "Invalid content type. image_url is only supported by certain models."
            ),
            {"image"},
        ),
        (
            ProviderError("'input_audio' is not supported by this model", status=422),
            {"audio"},
        ),
        (ProviderError("Bad request", code="unsupported_audio_input"), {"audio"}),
        (ProviderError("当前模型不支持图片输入"), {"image"}),
        (ProviderError("当前模型不支持图片和音频同时输入"), set()),
        (
            ProviderError(
                "This model does not support image, audio and video input simultaneously."
            ),
            set(),
        ),
        (
            ProviderError("This model does not support image, audio and video inputs."),
            {"image", "audio", "video"},
        ),
        (
            ProviderError("Unsupported image, audio or video in this request."),
            set(),
        ),
        (ProviderError("不支持图片数量超过一张"), set()),
        (ProviderError("Only supports text input."), {"image", "audio", "video"}),
        (ProviderError("Bad request."), set()),
        (ProviderError("Unsupported modality"), set()),
        (ProviderError("image_url is not supported", status=401), set()),
        (ProviderError("Audio input is not supported", status=403), set()),
        (ProviderError("Video input is not supported", status=429), set()),
        (ProviderError("Video input is not supported", status=503), set()),
        (ProviderError("Unsupported image format."), set()),
        (ProviderError("Video codec is not supported."), set()),
        (ProviderError("Invalid input_audio data."), set()),
        (ProviderError("Audio input is not supported in this encoding."), set()),
        (ProviderError("This model does not support image generation."), set()),
        (ProviderError("Images are not supported above this size."), set()),
        (ProviderError("Images are not supported larger than 5MB."), set()),
        (ProviderError("Image input is not supported for PNG files."), set()),
        (ProviderError("Images are not supported in system messages."), set()),
        (ProviderError("Images are not supported with this option."), set()),
        (ProviderError("This model does not support multiple images."), set()),
        (TimeoutError("Images are not supported"), set()),
    ],
)
def test_only_explicit_rejections_are_observed(error, expected) -> None:
    service = ModelCapacityService(ContextCompactionConfig(), snapshot=lambda: None)
    model = _model()
    kinds = {"audio", "image", "video"}
    assert record_rejection(model, service, error, kinds) == expected
    metadata = service.resolve(model).metadata
    for kind in kinds:
        assert getattr(metadata, f"{kind}_input") is (
            False if kind in expected else None
        )


def test_unknown_inputs_require_a_wire_adapter_and_ignore_legacy_switch() -> None:
    service = ModelCapacityService(ContextCompactionConfig(), snapshot=lambda: None)
    model = _model()
    assert media_protocol(model, service, "image") == "image"
    assert media_protocol(model, service, "audio") == "chat_completions"
    assert not media_protocol(model, service, "video")
    assert not record_rejection(
        model, service, ProviderError("Audio input is unsupported."), {"image"}
    )
    google = model.model_copy(
        update={"provider": ModelProvider(provider="Google", name="google")}
    )
    assert media_protocol(google, service, "audio") == "google"
    assert media_protocol(google, service, "video") == "google"


def test_observations_survive_restart_and_isolate_routes(
    temporary_database_manager, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = temporary_database_manager
    db.initialize_tables()
    with db.session_scope() as session:
        session.add(ModelProviderORM(name="gateway", provider="openai compatible"))
    config = ContextCompactionConfig()
    service = ModelCapacityService(config, database=db)
    model = _model()
    record_success(model, service, {"audio", "image"})
    record_rejection(
        model, service, ProviderError("Image inputs are unsupported"), {"image"}
    )
    restored = ModelCapacityService(config, database=db)
    metadata = restored.resolve(model).metadata
    assert metadata.image_input is False
    assert metadata.audio_input is True
    assert metadata.video_input is None
    assert not media_protocol(model, restored, "image")
    same = model.model_copy(
        update={"api_mode": "chat_completions", "display_name": "label"}
    )
    assert not media_protocol(same, restored, "image")
    for update in (
        {"provider": model.provider.model_copy(update={"name": "other"})},
        {
            "provider": model.provider.model_copy(
                update={"base_url": "https://other.invalid"}
            )
        },
        {"model_name": model.model_name.lower()},
        {"api_mode": "responses"},
        {"extra_params": {"previous_response_id": "previous"}},
    ):
        other = model.model_copy(update=update)
        assert media_protocol(other, restored, "image") == "image"
        assert restored.resolve(other).metadata.audio_input is None
    future = datetime.now(UTC) + timedelta(days=8)
    monkeypatch.setattr("services.model_capacity_service._utc_now", lambda: future)
    assert restored.resolve(model).metadata.image_input is None
    with db.session_scope() as session:
        session.delete(session.get(ModelProviderORM, "gateway"))
    with db.session_scope() as session:
        assert session.scalar(select(ModelMediaObservationORM)) is None


@pytest.mark.parametrize("dialect", [postgresql.dialect(), sqlite.dialect()])
def test_media_observation_schema_compiles(dialect) -> None:
    table = Base.metadata.tables[ModelMediaObservationORM.__tablename__]
    ddl = str(CreateTable(table).compile(dialect=dialect))
    assert "PRIMARY KEY (provider_name, fingerprint, modality)" in ddl
    assert "ON DELETE CASCADE" in ddl


def _mock_analysis(monkeypatch: pytest.MonkeyPatch, *, ocr: str, retry_error: str = ""):
    calls = []

    class SourceModel:
        def bind_tools(self, tools):
            return self

        async def ainvoke(self, messages):
            content = next(m.content for m in messages if isinstance(m, HumanMessage))
            calls.append((self, content))
            if len(calls) == 1:
                raise ProviderError("The model does not support image inputs.")
            if retry_error:
                raise RuntimeError(retry_error)
            return AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "mark_jd_extraction_success",
                        "args": {"jd_text": ocr},
                        "id": "source",
                    }
                ],
            )

    class Structured:
        async def ainvoke(self, messages, **kwargs):
            return JobDescriptionEx(job_title="Engineer", blocks=[])

    monkeypatch.setattr(
        "agent.graphs.model_call.load_chat_model", lambda selection: SourceModel()
    )
    monkeypatch.setattr(
        "agent.agents.jd_analyzer.agent.load_structured_model",
        lambda *args, **kwargs: Structured(),
    )
    monkeypatch.setattr(
        "utils.document_parser.extract_image_data_url_ocr", lambda image: ocr
    )
    return calls


def test_jd_page_and_chat_tool_share_ocr_after_explicit_rejection(
    temporary_app_config: Config, screenshot_png: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = _mock_analysis(monkeypatch, ocr="Build APIs")
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        selection_id = _create_model_selection(client)
        response = client.post(
            "/job-descriptions",
            data={"selection_id": str(selection_id), "jd_text": "Context"},
            files={"files": ("job.png", screenshot_png, "image/png")},
        )
        assert "event: model_error" not in response.text
        result = _sse_payload(response, "final")["job_description"]
        assert result["status"] == "parsed"
        assert len(calls) == 2
        assert calls[0][0] is calls[1][0]
        assert calls[0][1][1]["type"] == "image_url"
        assert "Context" in calls[1][1][0]["text"]
        assert "Build APIs" in calls[1][1][1]["text"]
        assert (
            client.get("/model-selections").json()[0]["metadata"]["image_input"]
            is False
        )
        with app.state.database.session_scope() as session:
            selection = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(selection_id)
        tool = get_analysis_tools(app.state.analysis_service)[1]
        assert selection is not None and client.portal is not None
        artifact = client.portal.call(
            _invoke, tool, {"file_ids": result["source_image_file_ids"]}, selection
        )
        assert artifact["status"] == "parsed"
        assert len(calls) == 3
        assert "Build APIs" in calls[-1][1][1]["text"]
        assert len(client.get("/ai/files").json()) == 1


@pytest.mark.parametrize(
    ("ocr", "retry_error", "expected_calls", "detail"),
    [
        ("  ", "", 1, "未从岗位描述截图中识别出有效文字"),
        ("Valid", "upstream failure", 2, "upstream failure"),
    ],
)
def test_jd_failure_is_terminal_and_visible(
    temporary_app_config: Config,
    screenshot_png: bytes,
    monkeypatch: pytest.MonkeyPatch,
    ocr,
    retry_error,
    expected_calls,
    detail,
) -> None:
    calls = _mock_analysis(monkeypatch, ocr=ocr, retry_error=retry_error)
    with TestClient(create_app(temporary_app_config)) as client:
        response = client.post(
            "/job-descriptions",
            data={"selection_id": str(_create_model_selection(client))},
            files={"files": ("job.png", screenshot_png, "image/png")},
        )
        assert detail in _sse_payload(response, "error")["detail"]
        assert len(calls) == expected_calls
        assert client.get("/job-descriptions").json()[0]["status"] == "failed"
