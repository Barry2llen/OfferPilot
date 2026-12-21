"""Offline provider and wire-level regression coverage for model metadata."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage

from agent.compaction import DefaultContextBudgetPolicy
from agent.models.chat import load_chat_model
from agent.models.output_limits import (
    main_output_selection,
    minimum_output_limit,
    summary_output_selection,
    summary_request_options,
)
from db.repositories import ModelSelectionRepository
from main import create_app
from schemas.config import ContextCompactionConfig
from schemas.model_provider import ModelProvider
from schemas.model_selection import ModelSelection
from services.catalog_snapshot import PRESETS, CatalogSnapshot
from services.model_capacity_service import ModelCapacityService
from services.model_discovery import DiscoveryEndpoint
from services.model_facts import ModelFacts
from services.model_selection_service import ModelSelectionService
from utils.model_connection import request_protocol, resolve_model_connection


@pytest.fixture(autouse=True)
def isolated_routes(monkeypatch):
    monkeypatch.setattr("utils.model_connection.load_dotenv", lambda **_: None)
    for key in (
        "LC_OUTPUT_VERSION",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GEMINI_BASE_URL",
        "LANGSMITH_GATEWAY",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_API_URL",
    ):
        monkeypatch.delenv(key, raising=False)


def gateway(name="team"):
    return ModelProvider(
        provider="OpenAI Compatible",
        name=name,
        base_url="https://relay.invalid/v1",
        api_key="private-test-key",
        catalog_provider_id="openai",
    )


def reference():
    data = {
        provider: {
            "id": provider,
            "models": {
                "standard": {
                    "id": "standard",
                    "limit": {"context": 256_000, "output": 32_768},
                    "modalities": {"input": ["text", "image", "audio"]},
                    "reasoning": True,
                    "tool_call": True,
                    "cost": {"input": 1, "output": 2},
                }
            },
        }
        for provider in PRESETS
    }
    return CatalogSnapshot.from_upstream(json.dumps(data).encode(), etag=None)


def test_picker_link_override_budget_and_wire_identity(
    temporary_app_config, monkeypatch
):
    requests = []

    async def send(_transport, request):
        requests.append(request)
        assert request.url.host == "relay.invalid"
        assert request.headers["authorization"] == "Bearer private-test-key"
        assert request.method == "GET"
        return httpx.Response(
            200,
            json={
                "data": [
                    {"id": "standard"},
                    {
                        "id": "Team/Chat:pilot",
                        "name": "My gateway",
                        "context_window": 90_000,
                        "max_output_tokens": 16_000,
                        "supports_image_input": False,
                        "tool_call": False,
                        "pricing": {"prompt": "0"},
                    },
                    {"id": "Team/Chat:pilot"},
                    {"id": None},
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    reference().write(temporary_app_config.model_catalog.cache_dir / "current.json")
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        assert client.post("/model-providers", json=gateway().model_dump()).is_success
        result = client.post(
            "/model-providers/discover", params={"provider_name": "team"}
        )
        data = result.json()
        assert data["status"] == "complete"
        plain, detailed = data["models"]
        assert plain == {"id": "standard", "name": None}
        assert detailed["id"] == "Team/Chat:pilot" and detailed["name"] == "My gateway"
        assert detailed["features"]["image_input"] is False
        assert detailed["context_window_tokens"] == 90_000
        assert len(requests) == 1
        body = {"provider_name": "team", "model_name": "Team/Chat:pilot"}
        response = client.post("/model-selections", json=body)
        assert response.status_code == 200, response.text
        assert (
            "private-test-key" not in response.text
            and "fingerprint" not in response.text
        )
        saved = response.json()
        assert len(requests) == 1
        assert saved["metadata"]["image_input"] is False
        assert saved["metadata"]["audio_input"] is None
        assert saved["capacity"]["available_input_tokens"] == 60_000
        url = f"/model-selections/{saved['id']}"
        link = {"provider_id": "openai", "model_id": "standard"}
        linked = client.put(url, json={"catalog_model": link}).json()
        assert linked["catalog_model"] == link
        assert linked["model_name"] == body["model_name"]
        assert linked["capacity"]["context_window_tokens"] == 90_000
        assert linked["capacity"]["max_output_tokens"] == 16_000
        meta = linked["metadata"]
        assert meta["image_input"] is False and meta["audio_input"] is True
        assert (
            meta["video_input"] is False
            and meta["tool_call"] is False
            and meta["reasoning"] is True
        )
        assert meta["sources"]["image_input"]["kind"] == "provider"
        assert meta["sources"]["audio_input"]["kind"] == "catalog"
        assert meta["prices"]["input"] == {"unit": "USD/token", "value": 0}
        assert meta["prices"]["output"] == {"unit": "USD/1M tokens", "value": 2}
        assert meta["sources"]["prices.input"]["kind"] == "provider"
        assert meta["sources"]["prices.output"]["kind"] == "catalog"
        limits = {
            "context_window_tokens_override": 84_000,
            "max_input_tokens_override": 52_000,
            "max_output_tokens_override": 8192,
        }
        changed = client.put(url, json=limits).json()
        assert changed["catalog_model"] == link
        assert changed["context_window_tokens"] == 84_000
        assert changed["capacity"]["available_input_tokens"] == 42_000
        assert changed["capacity"]["sources"]["max_output_tokens"]["kind"] == "override"
        assert (
            client.put(url, json={"extra_params": {"max_tokens": 8193}}).status_code
            == 422
        )
        assert (
            client.put(url, json={"max_output_tokens_override": False}).status_code
            == 422
        )
        with app.state.database.session_scope() as session:
            selection = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(saved["id"])
        budget = app.state.context_budget_policy.resolve(selection)
        assert (
            budget.available_input_tokens
            == changed["capacity"]["available_input_tokens"]
        )
        assert budget.request_output_limit == 8192
        prepared = main_output_selection(
            selection, budget.request_output_limit, budget.connection
        )
        assert prepared.model_name == "Team/Chat:pilot"
        assert not any("catalog" in k or "override" in k for k in prepared.extra_params)
        assert len(requests) == 1
        reset = client.put(url, json={k: None for k in limits}).json()
        assert reset["capacity"]["max_output_tokens"] == 16_000
        assert (
            client.put(url, json={"catalog_model": None}).json()["metadata"][
                "audio_input"
            ]
            is None
        )
        same = client.post(
            "/model-selections",
            json={**body, "model_name": "standard", "supports_image_input": True},
        ).json()
        assert same["metadata"]["image_input"] is None
        assert same["capacity"]["discovery_status"] == "id_only"
        assert same["capacity"]["available_input_tokens"] == 98_000
        same_url = f"/model-selections/{same['id']}"
        assert (
            client.put(same_url, json={"catalog_model": link}).json()[
                "context_window_tokens"
            ]
            == 256_000
        )
        client.put(same_url, json=limits)
        moved = client.put(same_url, json={"model_name": "external"}).json()
        assert moved["catalog_model"] is None and all(moved[k] is None for k in limits)
        assert moved["metadata"]["image_input"] is None
        assert (
            client.post(
                "/model-providers/discover", params={"provider_name": "missing"}
            ).status_code
            == 404
        )
        assert (
            client.post(
                "/model-providers/discover",
                params={"provider_name": "team", "api_mode": "wrong"},
            ).status_code
            == 422
        )


@pytest.mark.parametrize(
    "options", [{"reasoning": {"summary": "auto"}}, {"previous_response_id": None}]
)
def test_auto_discovery_previews_and_caches_the_draft_protocol(
    temporary_app_config, monkeypatch, options
):
    requests: list[httpx.Request] = []
    model_name = "relay"

    async def send(_transport, request):
        requests.append(request)
        assert str(request.url) == "https://relay.invalid/v1/models"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": model_name,
                        "api_capabilities": {
                            "chat_completions": {
                                "context_length": 256_000,
                                "image_input": True,
                            },
                            "responses": {
                                "context_length": 64_000,
                                "image_input": False,
                            },
                        },
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    monkeypatch.delenv("LC_OUTPUT_VERSION", raising=False)
    path = "/model-providers/discover"
    query = {"provider_name": "team", "api_mode": "auto"}
    with TestClient(create_app(temporary_app_config)) as client:
        assert client.post("/model-providers", json=gateway().model_dump()).is_success
        default = client.post(path, params=query).json()["models"][0]
        assert default["context_window_tokens"] == 256_000
        assert default["features"]["image_input"] is True

        preview = client.post(
            path,
            params=query,
            json={
                "extra_params": {
                    **options,
                    "openai_api_base": "https://other.invalid/v1",
                }
            },
        ).json()["models"][0]
        assert preview["context_window_tokens"] == 64_000
        assert preview["features"]["image_input"] is False

        saved = client.post(
            "/model-selections",
            json={
                "provider_name": "team",
                "model_name": model_name,
                "extra_params": options,
            },
        ).json()
        assert saved["capacity"]["context_window_tokens"] == 64_000
        assert saved["metadata"]["image_input"] is False
        assert len(requests) == 2


@pytest.mark.parametrize("second", ["ok", "timeout", "cycle"])
async def test_pages_keep_ids_and_never_follow_provider_urls(monkeypatch, second):
    provider = ModelProvider(name="google", provider="Google", api_key="test")
    calls = []

    async def send(_transport, request):
        assert request.url.host == "generativelanguage.googleapis.com"
        assert request.headers["x-goog-api-key"] == "test"
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={
                    "models": [
                        {"name": "models/first"},
                        {
                            "name": "models/embed",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ],
                    "nextPageToken": "https://foreign.invalid/+&",
                },
            )
        assert request.url.params["pageToken"] == "https://foreign.invalid/+&"
        if second == "timeout":
            raise httpx.ReadTimeout("unavailable")
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/second",
                        "inputTokenLimit": 55_000,
                        "outputTokenLimit": 2000,
                        "thinking": False,
                    }
                ],
                "nextPageToken": "https://foreign.invalid/+&"
                if second == "cycle"
                else "",
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    service = ModelCapacityService(ContextCompactionConfig())
    result = await service.list_models(provider, "auto")
    assert len(calls) == 2
    assert result.status == ("complete" if second == "ok" else "partial")
    assert [m.id for m in result.models] == (
        ["first"] if second == "timeout" else ["first", "second"]
    )
    if second == "ok":
        selection = ModelSelection(provider=provider, model_name="second")
        discovery = await service.discover(selection)
        assert discovery and discovery.limits.max_input_tokens == 55_000
        assert discovery.features.reasoning is False and len(calls) == 2


async def test_partial_refresh_ages_fields_independently_and_drops_previous_scope(
    monkeypatch,
):
    now = datetime(2026, 12, 1, tzinfo=UTC)
    monkeypatch.setattr("services.model_capacity_service._utc_now", lambda: now)
    rows = [
        {"context_length": 160_000, "image_input": True, "audio_input": False},
        {"max_output_tokens": 5000},
        {},
        {"video_input": True},
    ]

    async def send(_transport, request):
        return httpx.Response(200, json={"data": [{"id": "relay", **rows.pop(0)}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    service = ModelCapacityService(ContextCompactionConfig())
    selected = ModelSelection(provider=gateway(), model_name="relay")
    selected.capacity_discovery = await service.discover(selected)
    first = service.resolve(selected)
    assert first.metadata.image_input and first.metadata.audio_input is False
    for change in (
        {"provider": gateway("second")},
        {"api_mode": "responses"},
        {"extra_params": {"previous_response_id": "turn"}},
        {"provider": gateway().model_copy(update={"api_key": "changed"})},
    ):
        other = service.resolve(selected.model_copy(update=change))
        assert (
            other.metadata.image_input is None
            and other.limits.context_window_tokens is None
        )
    now += timedelta(days=4)
    selected.capacity_discovery = await service.discover(selected, force=True)
    partial = service.resolve(selected)
    assert partial.metadata.image_input and partial.uses_stale_cache
    assert (
        partial.metadata.sources["image_input"] == first.metadata.sources["image_input"]
    )
    assert partial.limits.max_output_tokens == 5000
    now += timedelta(days=4)
    selected.capacity_discovery = await service.discover(selected, force=True)
    after = service.resolve(selected)
    assert (
        after.metadata.image_input is None
        and after.limits.context_window_tokens is None
    )
    assert after.limits.max_output_tokens == 5000
    assert after.discovery_status == "id_only" and after.uses_stale_cache
    selected.api_mode = "responses"
    selected.capacity_discovery = await service.discover(selected)
    fresh = service.resolve(selected)
    assert fresh.metadata.video_input and fresh.limits.max_output_tokens is None


def test_protocol_specific_values_unknowns_and_pricing():
    facts = ModelFacts.from_provider(
        {
            "context_length": 128_000,
            "max_output_tokens": False,
            "architecture": {"input_modalities": ["text", "audio"]},
            "pricing": {"prompt": "-1", "completion": "0.000003", "image": "nan"},
            "supported_parameters": ["tools", "reasoning"],
            "api_capabilities": {"responses": {"context_window": 96_000}},
        },
        "responses",
    )
    assert (
        facts.limits.context_window_tokens == 96_000
        and facts.limits.max_output_tokens is None
    )
    assert facts.features.image_input is False and facts.features.audio_input
    assert facts.features.tool_call and facts.features.reasoning
    assert facts.features.prices["input"].value is None
    assert (
        facts.features.prices["output"].value == 0.000003
        and "image" not in facts.features.prices
    )
    native = ModelFacts.from_provider(
        {
            "capabilities": {
                "image_input": {"supported": False},
                "thinking": {"supported": True},
            }
        },
        "anthropic",
    )
    assert native.features.image_input is False and native.features.audio_input is None
    assert native.features.reasoning is True


@pytest.mark.parametrize(
    ("mode", "extra", "protocol"),
    [
        ("auto", {}, "chat_completions"),
        ("auto", {"previous_response_id": "prior"}, "responses"),
        ("responses", {}, "responses"),
        ("chat_completions", {"reasoning": {"summary": "auto"}}, "chat_completions"),
    ],
)
def test_actual_protocol_matches_prepared_budget_and_raw_id(
    monkeypatch, mode, extra, protocol
):
    selection = ModelSelection(
        provider=gateway(),
        model_name="Team/Chat:pilot",
        catalog_model={"provider_id": "openai", "model_id": "standard"},
        api_mode=mode,
        extra_params=extra,
        max_output_tokens_override=8192,
    )
    policy = DefaultContextBudgetPolicy(ContextCompactionConfig())
    budget = policy.resolve(selection)
    assert request_protocol(selection, budget.connection) == protocol
    assert minimum_output_limit(selection, budget.connection) == (
        16 if protocol == "responses" else 1
    )
    monkeypatch.setenv("LC_OUTPUT_VERSION", "responses/v1")
    prepared = main_output_selection(
        selection, budget.request_output_limit, budget.connection
    )
    load_chat_model.cache_clear()
    try:
        model = load_chat_model(prepared, disable_streaming=True)
        payload = model._get_request_payload([HumanMessage(content="hello")])
        assert payload["model"] == "Team/Chat:pilot"
        assert ("input" in payload) == (protocol == "responses")
        assert (
            payload[
                "max_output_tokens"
                if protocol == "responses"
                else "max_completion_tokens"
            ]
            == 8192
        )
    finally:
        load_chat_model.cache_clear()


async def test_discovery_rejects_changed_routes_and_cross_origin_redirects(monkeypatch):
    calls = []

    async def send(_transport, request):
        calls.append(request)
        assert request.url.host == "relay.invalid"
        return httpx.Response(
            302, headers={"location": "https://foreign.invalid/v1/models"}
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    service = ModelCapacityService(ContextCompactionConfig())
    result = await service.list_models(gateway(), "auto")
    assert result.status == "unavailable" and len(calls) == 1
    model = ModelSelection(
        provider=gateway(),
        model_name="relay",
        extra_params={"openai_api_base": "https://foreign.invalid/v1"},
    )
    assert not DiscoveryEndpoint.for_route(
        model.provider, resolve_model_connection(model)
    )
    assert await service.discover(model) is None
    monkeypatch.setenv("DEEPSEEK_API_KEY", "native-only")
    custom = ModelProvider(
        name="DS", provider="DeepSeek", base_url="https://relay.invalid/v1"
    )
    await service.list_models(custom, "auto")
    assert len(calls) == 2 and "authorization" not in calls[-1].headers


async def test_protocol_switch_ignores_late_refresh_but_preserves_manual_values(
    temporary_app_config, monkeypatch
):
    current = {"context_window": 100_000, "image_input": True}

    async def handle(_transport, request):
        return httpx.Response(200, json={"data": [{"id": "relay", **current}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", handle)
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        client.post("/model-providers", json=gateway().model_dump())
        link = {"provider_id": "google", "model_id": "not-in-snapshot"}
        body = {
            "provider_name": "team",
            "model_name": "relay",
            "api_mode": "chat_completions",
            "max_output_tokens_override": 3500,
            "catalog_model": link,
        }
        saved = client.post("/model-selections", json=body).json()
        assert saved["metadata"]["image_input"] is True
        url = f"/model-selections/{saved['id']}"
        with app.state.database.session_scope() as session:
            previous = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(saved["id"])
        service = app.state.context_budget_policy.capacity_service
        late = await service.discover(previous, force=True)
        current.clear()
        current["video_input"] = False
        switched = client.put(url, json={"api_mode": "responses"}).json()
        assert switched["id"] == saved["id"] and switched["catalog_model"] == link
        assert switched["capacity"]["max_output_tokens"] == 3500
        assert switched["capacity"]["context_window_tokens"] is None
        assert (
            switched["metadata"]["video_input"] is False
            and switched["metadata"]["image_input"] is None
        )
        assert client.post("/model-selections", json=body).status_code == 409
        with app.state.database.session_scope() as session:
            writer = ModelSelectionService(ModelSelectionRepository(session))
            # Simulate completion after the user has saved a different protocol.
            writer.store_discovery(
                saved["id"],
                late.model_copy(
                    update={"checked_at": datetime.now(UTC) + timedelta(seconds=1)}
                ),
                service.fingerprint,
            )
        assert client.get(url).json() == switched


async def test_anthropic_pagination_and_beta_isolation(monkeypatch):
    calls = []

    async def send(_transport, request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(
                200,
                json={"data": [{"id": "first"}], "has_more": True, "last_id": "first"},
            )
        assert request.url.params["after_id"] == "first"
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "id": "claude-test",
                        "max_input_tokens": 88_000,
                        "max_tokens": 8192,
                        "capabilities": {"image_input": {"supported": False}},
                    }
                ],
                "has_more": False,
            },
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    service = ModelCapacityService(ContextCompactionConfig())
    provider = ModelProvider(name="claude", provider="Anthropic", api_key="synthetic")
    models = await service.list_models(provider, "auto")
    assert [m.id for m in models.models] == ["first", "claude-test"]
    selected = ModelSelection(provider=provider, model_name="claude-test")
    selected.capacity_discovery = await service.discover(selected)
    resolved = service.resolve(selected)
    assert (
        resolved.limits.context_window_tokens == 88_000
        and resolved.metadata.image_input is False
    )
    changed = selected.model_copy(update={"extra_params": {"betas": ["alternate"]}})
    assert service.resolve(changed).metadata.image_input is None
    assert len(calls) == 2


async def test_auto_summary_uses_its_own_effective_protocol(monkeypatch):
    async def send(_transport, request):
        return httpx.Response(
            200, json={"data": [{"id": "relay", "max_output_tokens": 48_000}]}
        )

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    service = ModelCapacityService(ContextCompactionConfig())
    model = ModelSelection(
        provider=gateway(), model_name="relay", extra_params={"text": {}}
    )
    model.capacity_discovery = await service.discover(model)
    route = resolve_model_connection(model)
    assert request_protocol(model, route) == "responses"
    assert service.resolve(model).limits.max_output_tokens == 48_000
    summary = summary_request_options(model)
    assert request_protocol(summary, route) == "chat_completions"
    assert service.resolve(summary).limits.max_output_tokens is None
    assert (
        request_protocol(summary_output_selection(model, 512), route)
        == "chat_completions"
    )
    assert model.extra_params == {"text": {}}


@pytest.mark.parametrize("kind", ["anthropic", "google"])
async def test_single_model_lookup_stops_at_the_response_size_limit(monkeypatch, kind):
    class Body(httpx.AsyncByteStream):
        chunks_read = 0
        closed = False

        async def __aiter__(self) -> AsyncIterator[bytes]:
            for chunk in (b'      {"', b"oversize", b'": true}'):
                self.chunks_read += 1
                yield chunk

        async def aclose(self) -> None:
            self.closed = True

    body = Body()

    async def send(_transport, request):
        return httpx.Response(200, stream=body)

    monkeypatch.setattr("services.model_discovery._MAX_BYTES", 12)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    endpoint = DiscoveryEndpoint("https://metadata.invalid/v1/models", {}, kind)
    assert await endpoint.lookup("model", 2) is None
    assert body.chunks_read == 2
    assert body.closed


async def test_single_model_lookup_rejects_unrelated_response(monkeypatch):
    async def send(_transport, request):
        return httpx.Response(200, json={"id": "other", "max_input_tokens": 256_000})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    service = ModelCapacityService(ContextCompactionConfig())
    model = ModelSelection(
        provider=ModelProvider(name="messages", provider="Anthropic", api_key="demo"),
        model_name="custom",
    )
    model.capacity_discovery = await service.discover(model)
    assert service.resolve(model).limits.context_window_tokens is None


@pytest.mark.parametrize(
    ("provider_type", "env_name", "override", "official"),
    [
        ("OpenAI", "OPENAI_API_BASE", "openai_api_base", "https://api.openai.com/v1"),
        ("OpenAI", "OPENAI_BASE_URL", "openai_api_base", "https://api.openai.com/v1"),
        ("DeepSeek", "DEEPSEEK_API_BASE", "api_base", "https://api.deepseek.com/v1"),
        (
            "Anthropic",
            "ANTHROPIC_BASE_URL",
            "anthropic_api_url",
            "https://api.anthropic.com",
        ),
    ],
)
def test_environment_gateway_credentials_never_follow_model_overrides(
    temporary_app_config, monkeypatch, provider_type, env_name, override, official
):
    for name in ("OPENAI_API_BASE", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(env_name, "https://team-gateway.invalid/v1")
    calls = []

    async def capture(_transport, request):
        calls.append(request.url.host)
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", capture)
    with TestClient(create_app(temporary_app_config)) as client:
        created = client.post(
            "/model-providers",
            json={
                "provider": provider_type,
                "name": "from-env",
                "api_key": "gateway-key",
            },
        )
        assert created.is_success
        listing = client.post(
            "/model-providers/discover", params={"provider_name": "from-env"}
        )
        assert listing.json()["status"] == "unsupported"
        saved = client.post(
            "/model-selections",
            json={
                "provider_name": "from-env",
                "model_name": "company-model",
                "extra_params": {override: official},
            },
        )
        assert saved.is_success, saved.text
        path = f"/model-selections/{saved.json()['id']}"
        refreshed = client.post(f"{path}/capacity/refresh")
        assert calls == []
        assert refreshed.json()["capacity"]["discovery_status"] == "unsupported"


def test_protocol_overrides_are_merged_by_meaning_after_normalization():
    raw = {
        "context_window": 256_000,
        "max_output_tokens": 16_000,
        "image_input": True,
        "limit": {"input": 180_000},
        "reasoning": True,
        "tool_call": True,
        "pricing": {"prompt": "0.01", "completion": "0.03"},
        "api_capabilities": {
            "responses": {
                "context_length": 64_000,
                "output_limit": 4_000,
                "input_modalities": ["text"],
                "limit": {"input": -1},
                "capabilities": {"thinking": {"supported": False}},
                "tool_call": None,
                "pricing": {"prompt": "0"},
            }
        },
    }
    facts = ModelFacts.from_provider(raw, "responses")
    assert facts.limits.context_window_tokens == 64_000
    assert facts.limits.max_output_tokens == 4_000
    assert facts.limits.max_input_tokens == 180_000
    assert facts.features.image_input is False
    assert facts.features.reasoning is False and facts.features.tool_call is True
    assert facts.features.prices["input"].value == 0
    assert facts.features.prices["output"].value == 0.03
    generic = ModelFacts.from_provider(raw, "chat_completions")
    assert generic.limits.context_window_tokens == 256_000
    assert generic.limits.max_output_tokens == 16_000
    assert generic.features.image_input is True


def test_invalid_protocol_rejected_even_when_discovery_is_unsupported(
    temporary_app_config, monkeypatch
):
    monkeypatch.setenv("GOOGLE_GENAI_USE_VERTEXAI", "true")
    with TestClient(create_app(temporary_app_config)) as client:
        assert client.post(
            "/model-providers", json={"name": "vertex", "provider": "Google"}
        ).is_success
        url = "/model-providers/discover"
        params = {"provider_name": "vertex"}
        valid = client.post(url, params=params)
        assert valid.status_code == 200 and valid.json()["status"] == "unsupported"
        for locale, message in (
            ("zh-CN", "只有 OpenAI"),
            ("en-US", "API mode is only supported"),
        ):
            response = client.post(
                url,
                params={**params, "api_mode": "responses"},
                headers={"Accept-Language": locale},
            )
            assert response.status_code == 422
            assert message in response.json()["detail"]
