import asyncio
import json
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal

import httpx
import httpx2
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from langchain_openai import ChatOpenAI
from sqlalchemy import event

from agent.compaction import DefaultContextBudgetPolicy
from agent.models.chat import load_chat_model
from agent.models.output_limits import main_output_selection, summary_output_selection
from db.repositories import ModelSelectionRepository
from main import create_app
from schemas.config import Config, ContextCompactionConfig
from schemas.model_capacity import CapacityDiscovery, CapacityLimits
from schemas.model_provider import ModelProvider
from schemas.model_selection import ModelSelection, ThinkingSettings
from services.catalog_snapshot import PRESETS, CatalogSnapshot
from services.chat_runs import apply_thinking_override
from services.model_capacity_service import ModelCapacityService
from services.model_selection_service import ModelSelectionService
from utils.model_connection import resolve_model_connection


def provider(
    client: TestClient,
    name: str,
    kind: str,
    *,
    key: str | None = None,
    base: str | None = None,
) -> None:
    response = client.post(
        "/model-providers",
        json={
            "provider": kind,
            "name": name,
            "api_key": key,
            "base_url": base,
        },
    )
    assert response.status_code == 200, response.text


def model(client: TestClient, connection: str, name: str, **options: object) -> dict:
    response = client.post(
        "/model-selections",
        json={"provider_name": connection, "model_name": name, **options},
    )
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture(autouse=True)
def use_native_default_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("utils.model_connection.load_dotenv", lambda **_: None)
    for name in (
        "OPENAI_API_BASE",
        "OPENAI_BASE_URL",
        "OPENAI_API_KEY",
        "LC_OUTPUT_VERSION",
        "ANTHROPIC_API_URL",
        "ANTHROPIC_BASE_URL",
        "ANTHROPIC_API_KEY",
        "LANGSMITH_GATEWAY",
        "LANGSMITH_GATEWAY_API_KEY",
        "LANGSMITH_API_KEY",
        "GOOGLE_GENAI_USE_VERTEXAI",
        "GOOGLE_GEMINI_BASE_URL",
        "GOOGLE_VERTEX_BASE_URL",
        "GOOGLE_API_KEY",
        "GEMINI_API_KEY",
        "DEEPSEEK_API_BASE",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.mark.parametrize(
    ("kind", "base_url", "saved_key", "expected_key"),
    [
        ("OpenAI", None, None, "native-test-key"),
        ("OpenAI", "https://gateway.invalid/v1", None, None),
        ("OpenAI Compatible", "https://gateway.invalid/v1", None, None),
        ("OpenAI Compatible", "http://localhost:11434/v1", None, None),
        (
            "OpenAI Compatible",
            "https://gateway.invalid/v1",
            "connection-test-key",
            "connection-test-key",
        ),
    ],
)
def test_openai_environment_key_is_limited_to_the_official_connection(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    base_url: str | None,
    saved_key: str | None,
    expected_key: str | None,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "native-test-key")
    selected = ModelSelection(
        provider=ModelProvider(
            provider=kind, name="test", base_url=base_url, api_key=saved_key
        ),
        model_name="gpt-4o-mini",
    )

    model = load_chat_model(selected)

    assert isinstance(model, ChatOpenAI)
    expected_header = (
        {"Authorization": f"Bearer {expected_key}"} if expected_key else {}
    )
    assert model.root_client.auth_headers == expected_header
    assert model.root_async_client.auth_headers == expected_header


@pytest.mark.parametrize("gateway", [False, True])
async def test_anthropic_uses_the_resolved_environment_credentials(
    monkeypatch: pytest.MonkeyPatch, gateway: bool
) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "native-test-key")
    if gateway:
        monkeypatch.setenv("LANGSMITH_GATEWAY", "https://gateway.invalid")
        monkeypatch.setenv("LANGSMITH_GATEWAY_API_KEY", "gateway-test-key")

    requests: list[httpx.Request | httpx2.Request] = []

    async def send(_http, request: httpx.Request | httpx2.Request, **_options):
        requests.append(request)
        if request.method == "GET":
            return httpx.Response(
                200,
                request=request,
                json={"max_input_tokens": 180_000, "max_tokens": 3_500},
            )
        body = {"error": {"message": "synthetic transport response"}}
        if isinstance(request, httpx2.Request):
            return httpx2.Response(400, request=request, json=body)
        return httpx.Response(400, request=request, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    selected = ModelSelection(
        provider=ModelProvider(provider="Anthropic", name="env"),
        model_name="uncatalogued-model",
    )
    policy = DefaultContextBudgetPolicy(ContextCompactionConfig())
    discovered = await policy.capacity_service.discover(selected, force=True)
    if gateway:
        assert discovered is None
    else:
        assert discovered and discovered.available
    selected.capacity_discovery = discovered
    budget = policy.resolve(selected)
    assert budget.connection is not None
    prepared = main_output_selection(
        selected, budget.request_output_limit, budget.connection
    )
    client = load_chat_model(prepared, disable_streaming=True)
    with pytest.raises(Exception, match="synthetic transport response"):
        await client.ainvoke([HumanMessage(content="Resolve the correct credentials.")])

    target = "gateway.invalid" if gateway else "api.anthropic.com"
    key = "gateway-test-key" if gateway else "native-test-key"
    assert [call.method for call in requests] == (
        ["POST"] if gateway else ["GET", "POST"]
    )
    assert all(call.url.host == target for call in requests)
    assert all(call.headers["authorization"] == f"Bearer {key}" for call in requests)
    load_chat_model.cache_clear()


def test_override_lifecycle_isolated_by_connection_and_model(
    temporary_app_config: Config,
) -> None:
    settings = ContextCompactionConfig(
        model_context_windows={
            "same-model": 70_000,
            "OpenAI Compatible:same-model": 80_000,
            "first:same-model": 90_000,
        }
    )
    config = temporary_app_config.model_copy(update={"context_compaction": settings})
    with TestClient(create_app(config)) as client:
        provider(client, "first", "OpenAI Compatible", base="https://first.invalid/v1")
        provider(
            client, "second", "OpenAI Compatible", base="https://second.invalid/v1"
        )
        a = model(
            client,
            "first",
            "same-model",
            max_input_tokens_override=47_000,
            context_window_tokens_override=100_000,
        )
        b = model(
            client, "second", "same-model", context_window_tokens_override=110_000
        )
        c = model(client, "first", "another-model")
        url = f"/model-selections/{a['id']}"
        assert b["context_window_tokens_override"] == 110_000
        assert c["context_window_tokens_override"] is None
        assert a["capacity"]["available_input_tokens"] == 37_000
        assert a["capacity"]["sources"]["max_input_tokens"]["kind"] == "override"
        assert (
            client.put(url, json={"supports_image_input": True}).json()[
                "max_input_tokens_override"
            ]
            == 47_000
        )
        reset = client.put(url, json={"context_window_tokens_override": None}).json()
        assert reset["capacity"]["context_window_tokens"] == 90_000
        assert reset["capacity"]["sources"]["context_window_tokens"]["kind"] == "legacy"
        assert reset["max_input_tokens_override"] == 47_000
        moved = client.put(
            url,
            json={
                "provider_name": "second",
                "model_name": "moved",
                "context_window_tokens_override": 84_000,
            },
        ).json()
        assert moved["context_window_tokens_override"] == 84_000
        assert moved["max_input_tokens_override"] is None
        assert (
            client.put(url, json={"model_name": "renamed"}).json()[
                "context_window_tokens_override"
            ]
            is None
        )
        other = client.get(f"/model-selections/{b['id']}").json()
        assert other["context_window_tokens_override"] == 110_000


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5, "4096", 2_147_483_648])
def test_override_validation_rejects_coercions(
    temporary_app_config: Config, invalid: object
) -> None:
    with TestClient(create_app(temporary_app_config)) as client:
        provider(client, "gateway", "OpenAI Compatible")
        body = {
            "provider_name": "gateway",
            "model_name": "model",
            "context_window_tokens_override": invalid,
        }
        assert client.post("/model-selections", json=body).status_code == 422
        saved = model(client, "gateway", "model")
        response = client.put(
            f"/model-selections/{saved['id']}",
            json={"max_input_tokens_override": invalid},
        )
        assert response.status_code == 422


def capacity_catalog(
    limits: dict[str, dict[str, dict[str, int]]],
) -> CatalogSnapshot:
    payload = {
        key: {
            "id": key,
            "models": {
                name: {"id": name, "limit": limit}
                for name, limit in limits.get(key, {"other": {}}).items()
            },
        }
        for key in PRESETS
    }
    return CatalogSnapshot.from_upstream(json.dumps(payload).encode(), etag=None)


def test_native_catalog_is_exact_and_does_not_apply_to_gateways(
    temporary_app_config: Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def ids_only(_transport, request):
        assert request.method == "GET" and request.url.path.endswith("/models")
        return httpx.Response(200, json={"data": [{"id": "gpt-4o-mini"}]})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", ids_only)
    snapshot = capacity_catalog(
        {
            "openai": {
                "gpt-4.1-mini-2025-04-14": {"context": 342_000, "output": 9_000},
                "gpt-4o-mini": {"context": 140_000, "output": 16_000},
            }
        }
    )
    snapshot.write(temporary_app_config.model_catalog.cache_dir / "current.json")
    with TestClient(create_app(temporary_app_config)) as client:
        provider(client, "openai", "OpenAI")
        provider(
            client,
            "typed-proxy",
            "OpenAI",
            base="https://api.openai.com.example.invalid/v1",
        )
        provider(
            client, "compatible", "OpenAI Compatible", base="https://api.openai.com/v1"
        )
        pinned = model(client, "openai", "gpt-4.1-mini-2025-04-14")["capacity"]
        assert pinned["sources"]["max_output_tokens"]["kind"] == "catalog"
        assert pinned["context_window_tokens"] == 342_000
        assert pinned["max_output_tokens"] == 9_000
        for name, model_id in (
            ("openai", "gpt-4.1-mini"),  # Former alias and also in the bundled data.
            ("openai", "GPT-4o-mini"),
            ("openai", "gpt-4o-mini-special"),
            ("typed-proxy", "gpt-4o-mini"),
            ("compatible", "gpt-4o-mini"),
        ):
            capacity = model(client, name, model_id)["capacity"]
            assert capacity["context_window_tokens"] is None
            assert capacity["max_output_tokens"] is None
            assert capacity["fallback_context_window_tokens"] == 128_000
        invalid = client.post(
            "/model-selections",
            json={
                "provider_name": "openai",
                "model_name": "gpt-4o-mini",
                "extra_params": {"max_completion_tokens": 17_000},
            },
            headers={"Accept-Language": "en-US"},
        )
        assert invalid.status_code == 422 and "16000" in invalid.json()["detail"]


def test_bundled_limits_follow_the_actual_endpoint_for_all_presets(
    temporary_app_config: Config,
) -> None:
    with TestClient(create_app(temporary_app_config)) as client:
        catalog = client.get("/model-catalog").json()
        assert catalog["origin"] == "bundled"
        for preset in catalog["providers"]:
            name = preset["id"]
            provider(client, name, preset["provider"], base=preset["base_url"])
            entry = next(m for m in preset["models"] if (m["context"] or 0) > 50_000)
            saved = model(client, name, entry["id"])
            capacity = client.get(f"/model-selections/{saved['id']}").json()["capacity"]
            assert capacity["context_window_tokens"] == entry["context"]
            assert capacity["max_input_tokens"] == (entry["input_limit"] or None)
            assert capacity["max_output_tokens"] == (entry["output_limit"] or None)
            assert capacity["budget_semantics"] == "shared"
            assert capacity["fallback_context_window_tokens"] is None
            assert capacity["sources"]["context_window_tokens"] == {
                "kind": "catalog",
                "updated_at": catalog["fetched_at"],
            }


def test_catalog_refresh_updates_saved_budgets_by_route_without_changing_models(
    temporary_app_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = "Lab/Model:free"
    old = capacity_catalog(
        {
            "openrouter": {
                name: {"context": 180_000, "input": 118_000, "output": 9_000}
            },
            "deepseek": {name: {"context": 205_000}},
        }
    )
    old.write(temporary_app_config.model_catalog.cache_dir / "current.json")
    new = capacity_catalog(
        {"openrouter": {name: {"context": 270_000, "output": 12_000}}}
    )

    async def fetch(current):
        assert current.version == old.version
        return new

    monkeypatch.setattr("services.model_catalog.fetch_catalog", fetch)
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        provider(
            client,
            "route",
            "OpenAI Compatible",
            base="https://openrouter.ai:443/api/v1/",
        )
        provider(
            client, "proxy", "OpenAI Compatible", base="https://private.invalid/v1"
        )
        provider(client, "native", "DeepSeek", base="https://api.deepseek.com")
        for connection, preference in (("route", "deepseek"), ("proxy", "openrouter")):
            response = client.put(
                f"/model-providers/{connection}",
                json={"catalog_provider_id": preference},
            )
            assert response.status_code == 200
        proxy = model(client, "proxy", name)["capacity"]
        assert (
            not proxy["sources"] and proxy["fallback_context_window_tokens"] == 128_000
        )
        native = model(client, "native", name)
        assert native["capacity"]["context_window_tokens"] == 205_000
        redirected = client.put(
            f"/model-selections/{native['id']}",
            json={
                "extra_params": {
                    "api_base": "https://api.deepseek.com.example.invalid/v1"
                }
            },
        ).json()
        assert redirected["capacity"]["context_window_tokens"] is None

        saved = model(client, "route", name, display_name="Reader")
        assert saved["capacity"]["available_input_tokens"] == 108_000
        with app.state.database.session_scope() as session:
            selection = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(saved["id"])
        assert isinstance(selection, ModelSelection)
        policy = app.state.context_budget_policy
        before = policy.resolve(selection)
        assert before.request_output_limit == 9_000
        assert client.post("/model-catalog/refresh").status_code == 200
        updated = client.get(f"/model-selections/{saved['id']}").json()
        assert updated["model_name"] == name and updated["display_name"] == "Reader"
        assert updated["capacity"]["max_input_tokens"] is None
        assert updated["capacity"]["available_input_tokens"] == 240_000
        after = policy.resolve(selection)
        assert (
            after.available_input_tokens == 240_000
            and after.request_output_limit == 12_000
        )
        assert before.available_input_tokens == 108_000


def test_gemini_discovery_takes_precedence_and_only_exact_ids_fill_missing_limits(
    temporary_app_config: Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[str] = []
    capacity_catalog(
        {
            "google": {
                "gemini-3-flash-preview": {
                    "context": 740_000,
                    "input": 700_000,
                    "output": 52_000,
                },
                "gemini-4-carbon": {"context": 960_000, "output": 32_768},
                "incomplete": {"context": 0, "input": 0, "output": 0},
            }
        }
    ).write(temporary_app_config.model_catalog.cache_dir / "current.json")

    async def get(_http, url, *, headers):
        assert url.startswith(
            "https://generativelanguage.googleapis.com/v1beta/models/"
        )
        assert headers == {"x-goog-api-key": "google-test-key"}
        requests.append(url)
        name = url.split("/")[-1]
        input_limit, output_limit = {
            "gemini-4-carbon": (1_048_576, 1_048_576),
            "incomplete": (0, 0),
        }.get(name, (600_000, True))
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "name": f"models/{name}",
                "supportedGenerationMethods": ["generateContent"],
                "inputTokenLimit": input_limit,
                "outputTokenLimit": output_limit,
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    with TestClient(create_app(temporary_app_config)) as client:
        provider(client, "gemini", "Google", key="google-test-key")
        saved = model(
            client,
            "gemini",
            "gemini-3-flash-preview",
            max_input_tokens_override=61_000,
        )
        capacity = saved["capacity"]
        assert saved["context_window_tokens"] == 740_000
        assert saved["context_window_tokens_override"] is None
        assert capacity["context_window_tokens"] == 740_000
        assert capacity["budget_semantics"] == "shared"
        assert capacity["available_input_tokens"] == 51_000
        assert capacity["max_output_tokens"] == 52_000
        assert capacity["sources"]["max_output_tokens"]["kind"] == "catalog"
        assert capacity["sources"]["max_input_tokens"]["kind"] == "override"
        url = f"/model-selections/{saved['id']}"
        reset = client.put(url, json={"max_input_tokens_override": None}).json()
        assert reset["capacity"]["max_input_tokens"] == 600_000
        assert reset["capacity"]["sources"]["max_input_tokens"]["kind"] == "provider"
        assert reset["capacity"]["available_input_tokens"] == 590_000
        assert len(requests) == 1
        # The API path accepts models/, but the catalog requires the exact saved ID.
        unknown = model(client, "gemini", "models/gemini-3-flash-preview")["capacity"]
        assert unknown["budget_semantics"] == "unknown"
        assert unknown["context_window_tokens"] is None
        assert unknown["max_output_tokens"] is None
        assert unknown["max_input_tokens"] == 600_000
        assert unknown["available_input_tokens"] == 98_000
        assert unknown["fallback_context_window_tokens"] == 128_000
        carbon = model(client, "gemini", "gemini-4-carbon")["capacity"]
        assert carbon["budget_semantics"] == "shared"
        assert carbon["context_window_tokens"] == 960_000
        assert carbon["max_output_tokens"] == 1_048_576
        assert carbon["available_input_tokens"] == 930_000
        assert carbon["sources"]["context_window_tokens"]["kind"] == "catalog"
        assert carbon["sources"]["max_input_tokens"]["kind"] == "provider"
        assert carbon["sources"]["max_output_tokens"]["kind"] == "provider"
        incomplete = model(client, "gemini", "incomplete")["capacity"]
        assert incomplete["sources"] == {}
        assert incomplete["fallback_context_window_tokens"] == 128_000


@pytest.mark.parametrize("previous_semantics", ["separate", "shared"])
def test_legacy_gemini_discovery_keeps_observations_without_alias_rules(
    previous_semantics: Literal["separate", "shared"],
) -> None:
    service = ModelCapacityService(
        ContextCompactionConfig(default_max_context_tokens=94_000),
        snapshot=lambda: None,
    )
    selected = ModelSelection(
        provider=ModelProvider(provider="Google", name="google"),
        model_name="gemini-2.5-flash",
    )
    now = datetime.now(UTC)
    selected.capacity_discovery = CapacityDiscovery(
        fingerprint=service.fingerprint(selected),
        checked_at=now,
        observed_at=now,
        available=True,
        budget_semantics=previous_semantics,
        limits=CapacityLimits(max_input_tokens=800_000, max_output_tokens=31_000),
    )
    capacity = service.resolve(selected)
    assert capacity.limits.max_input_tokens == 800_000
    assert capacity.limits.max_output_tokens == 31_000
    assert capacity.budget_semantics == "unknown"
    assert capacity.fallback_context_window_tokens == 94_000
    assert capacity.input_budget(20_000, 10_000) == 64_000


def test_anthropic_cache_survives_restart_expires_and_invalidates(
    temporary_app_config: Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 2, 8, tzinfo=UTC)
    monkeypatch.setattr("services.model_capacity_service._utc_now", lambda: now)
    monkeypatch.setattr("services.model_capacity_service._DISCOVERY_TIMEOUT", 0.05)
    requests: list[tuple[str, str | None]] = []
    fail = False
    empty = False

    async def get(_http, url, *, headers):
        if url == "https://gateway.invalid/v1/models/claude-test":
            return httpx.Response(404, request=httpx.Request("GET", url))
        assert url == "https://api.anthropic.com/v1/models/claude-test"
        assert headers["anthropic-version"]
        key = headers["authorization"].removeprefix("Bearer ")
        requests.append((key, headers.get("anthropic-beta")))
        if fail:
            await asyncio.sleep(0.2)
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "id": "claude-test",
                "type": "model",
                "max_input_tokens": None
                if empty
                else (194_000 if key == "first" else 156_000),
                "max_tokens": None if empty else 3_500,
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    config = temporary_app_config.model_copy(
        update={
            "context_compaction": ContextCompactionConfig(
                model_context_windows={"a:claude-test": 105_000}
            ),
        }
    )
    with TestClient(create_app(config)) as first:
        provider(first, "a", "Anthropic", key="first")
        provider(first, "b", "Anthropic", key="second")
        a = model(first, "a", "claude-test", max_input_tokens_override=87_000)
        b = model(first, "b", "claude-test")
        assert a["capacity"]["context_window_tokens"] == 105_000
        assert a["capacity"]["max_output_tokens"] == 3_500
        assert a["capacity"]["available_input_tokens"] == 75_000
        assert b["capacity"]["context_window_tokens"] == 156_000
        a_url, b_url = f"/model-selections/{a['id']}", f"/model-selections/{b['id']}"

    with TestClient(create_app(config)) as client:
        changed_catalog = client.put(
            "/model-providers/a", json={"catalog_provider_id": "anthropic"}
        )
        assert changed_catalog.status_code == 200
        assert client.get(a_url).json()["capacity"] == a["capacity"]
        renamed = client.put(a_url, json={"display_name": "Reader"}).json()
        assert renamed["display_name"] == "Reader"
        assert renamed["capacity"] == a["capacity"]
        assert len(client.get("/model-selections").json()) == 2
        changed_generation = client.put(
            b_url,
            json={
                "thinking": {"type": "adaptive", "value": "low"},
                "extra_params": {"temperature": 0.4},
            },
        )
        assert changed_generation.status_code == 200
        assert changed_generation.json()["capacity"] == b["capacity"]
        assert len(requests) == 2
        now += timedelta(hours=25)
        stale = client.get(a_url).json()["capacity"]
        assert stale["uses_stale_cache"]
        assert (
            stale["sources"]["max_output_tokens"]["updated_at"]
            == a["capacity"]["sources"]["max_output_tokens"]["updated_at"]
        )
        refreshed = client.put(a_url, json={}).json()["capacity"]
        assert not refreshed["uses_stale_cache"] and len(requests) == 3
        now += timedelta(minutes=1)
        fail = True
        timed_out = client.post(f"{a_url}/capacity/refresh").json()
        assert timed_out["capacity"]["discovery_status"] == "unavailable"
        assert timed_out["capacity"]["uses_stale_cache"]
        assert timed_out["capacity"]["max_output_tokens"] == 3_500
        assert "first" not in timed_out["capacity"].values()
        fail = False
        empty = True
        empty_lookup = client.post(f"{b_url}/capacity/refresh").json()["capacity"]
        assert empty_lookup == client.get(b_url).json()["capacity"]
        assert empty_lookup["discovery_status"] == "unavailable"
        assert empty_lookup["uses_stale_cache"]
        assert empty_lookup["context_window_tokens"] == 156_000
        assert empty_lookup["max_output_tokens"] == 3_500
        assert empty_lookup["sources"] == b["capacity"]["sources"]
        assert empty_lookup["last_checked_at"] != b["capacity"]["last_checked_at"]
        now += timedelta(days=8)
        assert client.get(a_url).json()["capacity"]["max_output_tokens"] is None
        assert client.get(b_url).json()["capacity"]["max_output_tokens"] is None
        empty = False
        updated = client.put(
            a_url, json={"extra_params": {"betas": ["test-beta"]}}
        ).json()
        assert updated["capacity"]["max_output_tokens"] == 3_500
        assert requests[-1] == ("first", "test-beta")
        assert (
            client.put("/model-providers/a", json={"api_key": "rotated"}).status_code
            == 200
        )
        changed = client.get(a_url).json()
        assert changed["max_input_tokens_override"] == 87_000
        assert changed["capacity"]["last_checked_at"] is None
        assert (
            client.get(b_url).json()["capacity"]["last_checked_at"]
            == empty_lookup["last_checked_at"]
        )
        assert (
            client.post(f"{a_url}/capacity/refresh").json()["capacity"][
                "max_output_tokens"
            ]
            == 3_500
        )
        assert requests[-1] == ("rotated", "test-beta")
        assert (
            client.put(
                "/model-providers/a", json={"base_url": "https://gateway.invalid"}
            ).status_code
            == 200
        )
        custom = client.post(f"{a_url}/capacity/refresh").json()
        assert custom["max_input_tokens_override"] == 87_000
        assert custom["capacity"]["discovery_status"] == "unavailable"
        assert custom["capacity"]["max_output_tokens"] is None


@pytest.mark.parametrize(
    ("operation", "provider_limit", "expected_status"),
    [
        ("create", 100_000, 200),
        ("cached_update", 100_000, 200),
        ("expired_update", 100_000, 200),
        ("create", None, 422),
        ("expired_update", None, 422),
    ],
)
def test_model_selection_validates_output_after_capacity_discovery(
    temporary_app_config: Config,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    provider_limit: int | None,
    expected_status: int,
) -> None:
    app = create_app(temporary_app_config)
    now = datetime(2026, 12, 2, 8, tzinfo=UTC)
    name = "claude-test-model"
    capacity_catalog({"anthropic": {name: {"output": 64_000}}}).write(
        temporary_app_config.model_catalog.cache_dir / "current.json"
    )
    output_limit: int | None = 100_000
    requests: list[str] = []
    checked_out: set[int] = set()

    async def get(_http, url, *, headers):
        assert not checked_out
        assert url == f"https://api.anthropic.com/v1/models/{name}"
        assert headers["authorization"] == "Bearer test-key"
        requests.append(url)
        if output_limit is None:
            return httpx.Response(503, request=httpx.Request("GET", url))
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"max_input_tokens": 200_000, "max_tokens": output_limit},
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    monkeypatch.setattr("services.model_capacity_service._utc_now", lambda: now)
    output_options = {"max_tokens": 80_000}
    before: httpx.Response | None = None
    with TestClient(app, headers={"Accept-Language": "en-US"}) as client:
        pool = app.state.database.get_engine().pool
        event.listen(
            pool, "checkout", lambda _, record, __: checked_out.add(id(record))
        )
        event.listen(pool, "checkin", lambda _, record: checked_out.discard(id(record)))
        provider(client, "claude", "Anthropic", key="test-key")
        if operation == "create":
            output_limit = provider_limit
            url = "/model-selections"
            invalid = client.post(
                url,
                json={
                    "provider_name": "claude",
                    "model_name": name,
                    "extra_params": {"max_tokens": "80000"},
                },
            )
            assert invalid.status_code == 422
            assert not requests
            response = client.post(
                url,
                json={
                    "provider_name": "claude",
                    "model_name": name,
                    "extra_params": output_options,
                },
            )
        else:
            saved = model(client, "claude", name, extra_params={"max_tokens": 60_000})
            url = f"/model-selections/{saved['id']}"
            if operation == "expired_update":
                cached_update = client.put(url, json={"extra_params": output_options})
                assert cached_update.status_code == 200, cached_update.text
                now += timedelta(days=8)
                before = client.get(url)
                capacity = before.json()["capacity"]
                assert capacity["max_output_tokens"] == 64_000
                assert capacity["sources"]["max_output_tokens"]["kind"] == "catalog"
                output_limit = provider_limit
                response = client.put(url, json={"supports_image_input": True})
            else:
                response = client.put(url, json={"extra_params": output_options})

        assert response.status_code == expected_status, response.text
        assert len(requests) == (2 if operation == "expired_update" else 1)
        if expected_status == 422:
            assert "exceeds the model maximum of 64000" in response.json()["detail"]
            assert client.get(url).json() == (
                before.json() if before is not None else []
            )
        else:
            updated = response.json()
            assert updated["extra_params"] == output_options
            assert updated["capacity"]["max_output_tokens"] == 100_000
            assert (
                updated["capacity"]["sources"]["max_output_tokens"]["kind"]
                == "provider"
            )
            assert updated["capacity"]["budget_error"] is None
            assert updated["supports_image_input"] == (operation == "expired_update")


async def test_late_discovery_cannot_publish_after_credentials_change(
    temporary_app_config: Config,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def get(_http, url, *, headers):
        return httpx.Response(
            200, request=httpx.Request("GET", url), json={"max_input_tokens": 175_000}
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    app = create_app(temporary_app_config)
    with TestClient(app) as client:
        provider(client, "anthropic", "Anthropic", key="old-key")
        saved = model(client, "anthropic", "claude-test")
        with app.state.database.session_scope() as session:
            selection = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(saved["id"])
        assert isinstance(selection, ModelSelection)
        service = app.state.context_budget_policy.capacity_service
        late = await service.discover(selection, force=True)
        assert late is not None
        assert (
            client.put(
                "/model-providers/anthropic", json={"api_key": "new-key"}
            ).status_code
            == 200
        )
        with app.state.database.session_scope() as session:
            writer = ModelSelectionService(ModelSelectionRepository(session))
            writer.store_discovery(saved["id"], late, service.fingerprint)
        capacity = client.get(f"/model-selections/{saved['id']}").json()["capacity"]
        assert capacity["last_checked_at"] is None
        assert capacity["context_window_tokens"] is None


@pytest.mark.parametrize("legacy_fingerprint", [False, True])
async def test_thinking_override_keeps_discovered_limits(
    monkeypatch: pytest.MonkeyPatch, legacy_fingerprint: bool
) -> None:
    async def get(_http, url, *, headers):
        assert headers["x-goog-api-key"] == "test-key"
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={"inputTokenLimit": 40_000, "outputTokenLimit": 8_192},
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", get)
    selected = ModelSelection(
        provider=ModelProvider(provider="Google", name="google", api_key="test-key"),
        model_name="uncatalogued-model",
        thinking=ThinkingSettings(type="level", value="low"),
    )
    policy = DefaultContextBudgetPolicy(ContextCompactionConfig())
    discovery = await policy.capacity_service.discover(selected, force=True)
    assert discovery and discovery.available
    if legacy_fingerprint:
        # Reproduce the key written by the previous version using the saved settings.
        key = (
            1,
            "google",
            "Google",
            "uncatalogued-model",
            "auto",
            {},
            {"type": "level", "value": "low", "max_tokens": None},
            asdict(resolve_model_connection(selected)),
        )
        value = sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
        discovery = discovery.model_copy(update={"fingerprint": value})
    selected.capacity_discovery = discovery
    override = apply_thinking_override(selected, {"value": "high"})
    assert override.thinking and override.thinking.value == "high"
    assert selected.thinking and selected.thinking.value == "low"
    budget = policy.resolve(override)
    assert budget.capacity and budget.capacity.discovery_status == "available"
    assert budget.available_input_tokens == 30_000
    assert budget.request_output_limit == 8_192


def test_unknown_and_shared_budgets_enforce_both_applicable_limits() -> None:
    config = ContextCompactionConfig(safety_margin_tokens=20, reserved_output_tokens=80)
    policy = DefaultContextBudgetPolicy(config, ModelCapacityService(config))
    selection = ModelSelection(
        provider=ModelProvider(
            provider="OpenAI Compatible",
            name="gateway",
            base_url="https://provider.invalid/v1",
        ),
        model_name="model",
        context_window_tokens_override=1510,
        max_input_tokens_override=1350,
        extra_params={"max_completion_tokens": 190},
    )
    budget = policy.resolve(selection)
    assert budget.available_input_tokens == min(1510 - 190, 1350) - 20
    assert budget.reserved_output_tokens == budget.request_output_limit == 190
    selection = selection.model_copy(update={"context_window_tokens_override": None})
    budget = policy.resolve(selection)
    assert budget.capacity and budget.capacity.budget_semantics == "unknown"
    assert budget.available_input_tokens == 1330


@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
def test_model_without_a_usable_main_budget_is_identified(
    temporary_app_config: Config,
    locale: str,
) -> None:
    with TestClient(create_app(temporary_app_config)) as client:
        provider(client, "gateway", "OpenAI Compatible")
        saved = model(client, "gateway", "tiny", context_window_tokens_override=20_500)
        response = client.get(
            f"/model-selections/{saved['id']}", headers={"Accept-Language": locale}
        )
        assert response.headers["Content-Language"] == locale
        capacity = response.json()["capacity"]
        assert capacity["available_input_tokens"] is None
        assert "gateway/tiny" in capacity["budget_error"]
        assert ("上下文预算无效" if locale == "zh-CN" else "is invalid") in capacity[
            "budget_error"
        ]


@pytest.mark.parametrize(
    ("kind", "name", "mode", "host", "parameter", "expected"),
    [
        (
            "OpenAI",
            "gpt-4o-mini",
            "chat_completions",
            "api.openai.com",
            "max_completion_tokens",
            16_384,
        ),
        (
            "OpenAI",
            "gpt-4o-2024-08-06",
            "chat_completions",
            "api.openai.com",
            "max_completion_tokens",
            16_384,
        ),
        (
            "OpenAI",
            "uncatalogued-model",
            "chat_completions",
            "api.openai.com",
            "max_completion_tokens",
            None,
        ),
        (
            "OpenAI",
            "gpt-4.1-mini",
            "responses",
            "api.openai.com",
            "max_output_tokens",
            20_000,
        ),
        (
            "OpenAI Compatible",
            "gpt-4o-mini",
            "responses",
            "compatible.invalid",
            "max_output_tokens",
            None,
        ),
        (
            "DeepSeek",
            "deepseek-flash",
            "auto",
            "api.deepseek.com",
            "max_tokens",
            20_000,
        ),
        (
            "Anthropic",
            "capacity-fixture",
            "auto",
            "api.anthropic.com",
            "max_tokens",
            4096,
        ),
        (
            "Google",
            "gemini-3-flash-preview",
            "auto",
            "generativelanguage.googleapis.com",
            "maxOutputTokens",
            20_000,
        ),
    ],
)
async def test_prepared_main_budget_limit_matches_the_native_http_request(
    monkeypatch: pytest.MonkeyPatch,
    kind,
    name,
    mode,
    host,
    parameter,
    expected,
) -> None:
    async def send(_http, request: httpx.Request | httpx2.Request, **_options):
        calls.append(request)
        body = {
            "error": {
                "message": "synthetic transport response",
                "status": "INVALID_ARGUMENT",
            }
        }
        if isinstance(request, httpx2.Request):
            return httpx2.Response(400, request=request, json=body)
        return httpx.Response(400, request=request, json=body)

    calls: list[httpx.Request | httpx2.Request] = []
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr("google.genai._api_client.has_aiohttp", False)
    selection = ModelSelection(
        provider=ModelProvider(
            provider=kind,
            name="wire",
            api_key="test",
            base_url="https://compatible.invalid/v1"
            if kind == "OpenAI Compatible"
            else None,
        ),
        model_name=name,
        api_mode=mode,
    )
    budget = DefaultContextBudgetPolicy(ContextCompactionConfig()).resolve(selection)
    assert budget.connection is not None
    assert budget.request_output_limit == expected
    request_model = main_output_selection(
        selection, budget.request_output_limit, budget.connection
    )
    if kind == "OpenAI":
        monkeypatch.setenv("OPENAI_BASE_URL", "https://changed.invalid/v1")
    client = load_chat_model(request_model, disable_streaming=True)
    with pytest.raises(Exception, match="synthetic transport response"):
        await client.ainvoke([HumanMessage(content="Check the output cap.")])
    assert len(calls) == 1 and calls[0].url.host == host
    sent = json.loads(calls[0].content)
    if kind == "Google":
        sent = sent["generationConfig"]
    if expected is None:
        assert parameter not in sent
        assert budget.reserved_output_tokens == 20_000
    else:
        assert sent[parameter] == budget.request_output_limit
    assert selection.extra_params == {}
    load_chat_model.cache_clear()


@pytest.mark.parametrize(
    ("base_url", "field", "mode", "wire_field"),
    [
        ("http://127.0.0.1:11434/v1", None, "auto", "max_tokens"),
        ("https://proxy.invalid/v1", "max_tokens", "chat_completions", "max_tokens"),
        (
            "http://localhost:11434/v1",
            "max_completion_tokens",
            "chat_completions",
            "max_completion_tokens",
        ),
        ("https://proxy.invalid/v1", "max_tokens", "responses", "max_output_tokens"),
    ],
)
async def test_compatible_output_limits_reach_both_chat_and_summary_requests(
    monkeypatch: pytest.MonkeyPatch,
    base_url: str,
    field: str | None,
    mode: Literal["auto", "chat_completions", "responses"],
    wire_field: str,
) -> None:
    requests: list[httpx.Request] = []

    async def send(_http, request: httpx.Request, **_options):
        requests.append(request)
        return httpx.Response(
            400,
            request=request,
            json={"error": {"message": "synthetic transport response"}},
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    extra_params: dict[str, object] = {"max_tokens": 1600}
    if field is not None:
        extra_params["chat_completions_output_limit_field"] = field
    selection = ModelSelection(
        provider=ModelProvider(
            provider="OpenAI Compatible", name="wire", api_key="test", base_url=base_url
        ),
        model_name="local-model",
        api_mode=mode,
        extra_params=extra_params,
    )
    budget = DefaultContextBudgetPolicy(ContextCompactionConfig()).resolve(selection)
    assert budget.connection is not None
    main_model = load_chat_model(
        main_output_selection(
            selection, budget.request_output_limit, budget.connection
        ),
        disable_streaming=True,
    )
    summary_model = load_chat_model(
        summary_output_selection(selection, 800),
        disable_streaming=True,
        max_retries=0,
    )
    for model_client in (main_model, summary_model):
        with pytest.raises(Exception, match="synthetic transport response"):
            await model_client.ainvoke(
                [HumanMessage(content="Check the output limit.")]
            )
    assert len(requests) == 2
    for wire_request, expected in zip(requests, (1600, 800), strict=True):
        assert wire_request.url.path == (
            "/v1/responses" if mode == "responses" else "/v1/chat/completions"
        )
        sent = json.loads(wire_request.content)
        assert {
            key: sent[key]
            for key in sent
            if key in {"max_tokens", "max_completion_tokens", "max_output_tokens"}
        } == {wire_field: expected}
        assert "chat_completions_output_limit_field" not in sent
    load_chat_model.cache_clear()


@pytest.mark.parametrize("kind", ["OpenAI", "Anthropic", "Google"])
async def test_summary_sdks_do_not_retry_a_failed_http_request(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
) -> None:
    calls: list[httpx.Request | httpx2.Request] = []

    async def send(_http, request: httpx.Request | httpx2.Request, **_options):
        calls.append(request)
        body = {
            "error": {
                "message": "synthetic transport response",
                "status": "UNAVAILABLE",
            }
        }
        if isinstance(request, httpx2.Request):
            return httpx2.Response(503, request=request, json=body)
        return httpx.Response(503, request=request, json=body)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    monkeypatch.setattr("google.genai._api_client.has_aiohttp", False)
    selected = ModelSelection(
        provider=ModelProvider(provider=kind, name="wire", api_key="test"),
        model_name={
            "OpenAI": "gpt-4o-mini",
            "Anthropic": "claude-haiku-4-5",
            "Google": "gemini-3-flash-preview",
        }[kind],
    )
    summary_model = load_chat_model(
        summary_output_selection(selected, 1024),
        disable_streaming=True,
        max_retries=1 if kind == "Google" else 0,
    )
    with pytest.raises(Exception, match="synthetic transport response"):
        async with asyncio.timeout(4):
            await summary_model.ainvoke(
                [HumanMessage(content="Summarize the history.")]
            )
    assert len(calls) == 1
    load_chat_model.cache_clear()
