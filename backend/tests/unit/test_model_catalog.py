import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import get_args

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from openai import BadRequestError

from agent.models.chat import load_chat_model
from main import create_app
from schemas.config import Config
from schemas.model_provider import CatalogProviderId, ModelProvider
from schemas.model_selection import ModelSelection
from services import model_catalog
from services.catalog_snapshot import BUNDLED, PRESETS, SOURCE, CatalogSnapshot
from services.model_catalog import CatalogRefreshError, ModelCatalogService


def upstream(name: str = "Lab/Model:free") -> dict:
    return {
        key: {
            "id": key,
            "api": "https://untrusted.example/v1",
            "models": {
                name: {
                    "id": name,
                    "canonical_model_id": "other/id",
                    "tool_call": False,
                    "modalities": {"input": ["text", "image"]},
                    "limit": {"context": 12345},
                    "cost": {"input": 0, "cache_read": 0.002, "tiers": [{"input": 1}]},
                }
            },
        }
        for key in PRESETS
    }


def snapshot(name: str = "model") -> CatalogSnapshot:
    return CatalogSnapshot.from_upstream(
        json.dumps(upstream(name)).encode(), etag='"old"'
    )


def test_bundled_data_and_presets() -> None:
    data = CatalogSnapshot.read(BUNDLED)
    assert (
        set(data.models) == set(get_args(CatalogProviderId.__value__)) == set(PRESETS)
    )
    assert data.source == SOURCE and data.price_unit == "USD/1M tokens"
    assert len(data.models) == 13
    assert all(data.models.values())
    assert data.schema_version == 2
    assert all(any(m.release_date for m in entries) for entries in data.models.values())
    assert len(set(url for _, url in PRESETS.values())) == 13
    for key in ("openai", "google", "anthropic", "deepseek"):
        assert PRESETS[key][0].lower() == key
    assert all(
        protocol == "OpenAI Compatible"
        for key, (protocol, _) in PRESETS.items()
        if key not in {"openai", "google", "anthropic", "deepseek"}
    )
    assert "MIT License" in BUNDLED.with_name("LICENSE").read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2024-02-29", "2024-02-29"),
        ("2025-09", "2025-09"),
        ("2025-02-29", None),
        ("2025-13", None),
        ("unknown", None),
        (None, None),
    ],
)
def test_release_date_precision_and_optional_values(raw, expected) -> None:
    payload = upstream("test")
    payload["google"]["models"]["test"].update(
        release_date=raw, last_updated="2026-10-12"
    )
    data = CatalogSnapshot.from_upstream(json.dumps(payload).encode(), etag=None)
    assert data.models["google"][0].release_date == expected
    assert data.models["openai"][0].release_date is None


async def test_legacy_cache_dates_use_exact_provider_and_model(
    tmp_path: Path, monkeypatch
) -> None:
    cached = snapshot().model_copy(update={"schema_version": 1})
    cached.write(tmp_path / "current.json")
    bundle = upstream("model")
    bundle["openai"]["models"]["model"]["release_date"] = "2025-10-03"
    bundle["google"]["models"]["model"]["release_date"] = "2025-09"
    bundle["deepseek"] = upstream("different")["deepseek"]
    bundle["deepseek"]["models"]["different"]["release_date"] = "2026-01-01"
    bundled = CatalogSnapshot.from_upstream(json.dumps(bundle).encode(), etag=None)
    monkeypatch.setattr(model_catalog, "_read_bundle", lambda: bundled)
    service = ModelCatalogService(tmp_path, auto_update=False)
    await service.start()
    view = service.view()
    assert view.origin == "cache" and view.version != cached.version
    models = {provider.id: provider.models[0] for provider in view.providers}
    assert models["openai"].release_date == "2025-10-03"
    assert models["google"].release_date == "2025-09"
    assert models["deepseek"].id == "model" and models["deepseek"].release_date is None

    async def send(self, request):
        assert "if-none-match" not in request.headers
        return httpx.Response(200, json=bundle)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    await service.refresh()
    assert CatalogSnapshot.read(tmp_path / "current.json").version == bundled.version
    await service.shutdown()


async def test_gateway_uses_original_connection_and_model_id() -> None:
    selection = ModelSelection(
        provider=ModelProvider(
            name="company",
            provider="OpenAI Compatible",
            base_url="https://gateway.example/v1",
            api_key="mock-key",
            catalog_provider_id="alibaba-cn",
        ),
        model_name="Team/Chat:pilot",
        display_name="My local alias",
        api_mode="chat_completions",
    )
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(400, json={"error": {"message": "mock rejection"}})

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        try:
            model = load_chat_model(selection, http_async_client=client, max_retries=0)
            with pytest.raises(BadRequestError, match="mock rejection"):
                await model.ainvoke([HumanMessage(content="hello")])
        finally:
            load_chat_model.cache_clear()
    assert len(requests) == 1
    assert str(requests[0].url) == "https://gateway.example/v1/chat/completions"
    assert requests[0].headers["Authorization"] == "Bearer mock-key"
    body = json.loads(requests[0].content)
    assert body["model"] == "Team/Chat:pilot"
    assert "display_name" not in body
    assert "My local alias" not in requests[0].content.decode()
    assert "catalog_provider_id" not in body


def test_local_read_refresh_and_failure(
    temporary_app_config: Config, monkeypatch
) -> None:
    requests = []
    payload = upstream()
    payload["openai"]["models"]["Lab/Model:free"].pop("cost")
    payload["openrouter"]["models"]["Lab/Model:free"]["release_date"] = "2026-01-02"

    async def send(self, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=payload, headers={"ETag": '"new"'})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    with TestClient(create_app(temporary_app_config)) as client:
        local = client.get("/model-catalog?provider_id=google").json()
        assert local["origin"] == "bundled" and not local["auto_update"]
        assert [p["id"] for p in local["providers"]] == ["google"]
        invalid = client.get("/model-catalog?provider_id=invalid")
        assert invalid.status_code == 422
        details = invalid.json()["detail"]
        assert isinstance(details, list) and len(details) == 1
        assert details[0]["loc"] == ["query", "provider_id"]
        assert set(details[0]) == {"loc", "type", "msg"}
        assert not requests
        result = client.post("/model-catalog/refresh")
        assert result.status_code == 200
        assert len(requests) == 1
        assert str(requests[0].url) == SOURCE
        assert "authorization" not in requests[0].headers
        data = result.json()
        assert data["origin"] == "cache" and data["version"] != local["version"]
        assert data["providers"][0]["models"][0]["cost"] is None
        assert "untrusted" not in result.text
        entry = client.get("/model-catalog?provider_id=openrouter").json()["providers"][
            0
        ]["models"][0]
        assert entry["id"] == "Lab/Model:free"
        assert entry["release_date"] == "2026-01-02"
        assert entry["input_modalities"] == ["text", "image"]
        assert entry["tool_call"] is False and entry["reasoning"] is None
        assert entry["context"] == 12345 and entry["output_limit"] is None
        assert entry["cost"]["input"] == 0 and entry["cost"]["output"] is None
        assert entry["cost"]["tiers"] == [{"input": 1}]
        assert entry["cost"]["cache_read"] == 0.002
        payload.pop("google")
        for locale, word in [("zh-CN", "失败"), ("en-US", "failed")]:
            failed = client.post(
                "/model-catalog/refresh", headers={"Accept-Language": locale}
            )
            assert failed.status_code == 503 and word in failed.json()["detail"]
            assert failed.headers["content-language"] == locale
            assert client.get("/model-catalog").json() == data
        spec = client.get("/openapi.json").json()
        validation = spec["paths"]["/model-catalog"]["get"]["responses"]["422"]
        error_schema = validation["content"]["application/json"]["schema"]
        schemas = spec["components"]["schemas"]
        detail_schema = schemas[error_schema["$ref"].split("/")[-1]]["properties"][
            "detail"
        ]
        assert detail_schema["type"] == "array"
        item_schema = schemas[detail_schema["items"]["$ref"].split("/")[-1]]
        assert set(item_schema["required"]) == set(details[0])
        assert (
            "release_date"
            in spec["components"]["schemas"]["CatalogModel"]["properties"]
        )
        assert "503" in spec["paths"]["/model-catalog/refresh"]["post"]["responses"]
        assert (
            "catalog_provider_id"
            in spec["components"]["schemas"]["ModelProviderUpdate"]["properties"]
        )


@pytest.mark.parametrize("error_type", [ImportError, httpx.InvalidURL])
def test_proxy_initialization_failure_keeps_local_catalog(
    temporary_app_config: Config, monkeypatch, error_type
) -> None:
    def fail(**_):
        raise error_type("private proxy configuration")

    with TestClient(create_app(temporary_app_config)) as client:
        original = client.get("/model-catalog").json()
        monkeypatch.setattr(httpx, "AsyncClient", fail)
        for locale, word in [("zh-CN", "失败"), ("en-US", "failed")]:
            response = client.post(
                "/model-catalog/refresh", headers={"Accept-Language": locale}
            )
            assert response.status_code == 503
            assert response.headers["content-language"] == locale
            assert word in response.json()["detail"]
            assert "private proxy" not in response.text
        assert client.get("/model-catalog").json() == original


async def test_automatic_check_retries_after_proxy_initialization_failure(
    tmp_path: Path, monkeypatch
) -> None:
    previous = snapshot("old")
    previous.checked_at -= timedelta(days=2)
    previous.write(tmp_path / "current.json")
    real_client = httpx.AsyncClient
    attempts = 0

    def client(**kwargs):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ImportError("missing optional SOCKS transport")
        transport = httpx.MockTransport(
            lambda _: httpx.Response(200, json=upstream("new"))
        )
        return real_client(transport=transport, **kwargs)

    assert model_catalog._RETRY_SECONDS == 3600
    monkeypatch.setattr(model_catalog, "_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    service = ModelCatalogService(tmp_path, auto_update=True)
    await service.start()
    try:
        async with asyncio.timeout(3):
            while service.view().version == previous.version:
                await asyncio.sleep(0.01)
        assert attempts == 2
        assert service.view("openai").providers[0].models[0].id == "new"
    finally:
        await service.shutdown()


async def test_conditional_check_and_size_limit(monkeypatch) -> None:
    old = snapshot()
    responses = [httpx.Response(304), httpx.Response(200, content=b"12345")]

    async def send(self, request):
        assert request.headers["if-none-match"] == '"old"'
        return responses.pop(0)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", send)
    new = await model_catalog.fetch_catalog(old)
    assert new.checked_at >= old.checked_at
    assert new.version == old.version and new.fetched_at == old.fetched_at
    monkeypatch.setattr(model_catalog, "_MAX_DOWNLOAD", 4)
    with pytest.raises(ValueError):
        await model_catalog.fetch_catalog(old)


@pytest.mark.parametrize("bad", [b"{}", b"null", b"{", b'{"openai":[]}'])
def test_reject_invalid_response(bad: bytes) -> None:
    with pytest.raises(ValueError):
        CatalogSnapshot.from_upstream(bad, etag=None)


async def test_rotation_corruption_and_unavailable(tmp_path: Path, monkeypatch) -> None:
    one, two = snapshot("first"), snapshot("second")
    one.write(tmp_path / "current.json")
    service = ModelCatalogService(tmp_path, auto_update=False)
    await service.start()

    async def fetch(current):
        return two

    monkeypatch.setattr(model_catalog, "fetch_catalog", fetch)
    await service.refresh()
    assert service.view().version == two.version
    assert CatalogSnapshot.read(tmp_path / "previous.json") == one
    await service.shutdown()
    current = tmp_path / "current.json"
    current.write_bytes(current.read_bytes().replace(b"second", b"tampered"))
    reboot = ModelCatalogService(tmp_path, auto_update=False)
    await reboot.start()
    assert reboot.view().origin == "previous" and reboot.view().version == one.version
    await reboot.refresh()
    assert CatalogSnapshot.read(tmp_path / "previous.json") == one
    await reboot.shutdown()
    for path in tmp_path.glob("*.json"):
        path.write_text("invalid")
    fallback = ModelCatalogService(tmp_path, auto_update=False)
    await fallback.start()
    assert fallback.view().origin == "bundled"

    def missing():
        raise FileNotFoundError

    monkeypatch.setattr(model_catalog, "_read_bundle", missing)
    broken = ModelCatalogService(tmp_path, auto_update=False)
    await broken.start()
    assert broken.view().origin == "unavailable"
    assert not broken.view().providers[0].models
    await broken.refresh()
    assert broken.view().version == two.version


async def test_storage_failure_and_timeout_keep_current(
    tmp_path: Path, monkeypatch
) -> None:
    one = snapshot()
    path = tmp_path / "current.json"
    one.write(path)
    service = ModelCatalogService(tmp_path, auto_update=False)
    await service.start()
    failures = [True, False]

    async def fetch(current):
        if failures.pop(0):
            raise httpx.ReadTimeout("timeout")
        return snapshot("replacement")

    def replace(self, target):
        if target == path:
            raise OSError("disk full")
        return original(self, target)

    original = Path.replace
    monkeypatch.setattr(model_catalog, "fetch_catalog", fetch)
    monkeypatch.setattr(Path, "replace", replace)
    for _ in range(2):
        with pytest.raises(CatalogRefreshError):
            await service.refresh()
        assert service.view().version == one.version
        assert CatalogSnapshot.read(path) == one
    assert len(list(tmp_path.iterdir())) == 2


async def test_daily_and_manual_updates_share_download(
    tmp_path: Path, monkeypatch
) -> None:
    before = snapshot("yesterday")
    before.checked_at = datetime.now(UTC) - timedelta(hours=25)
    before.write(tmp_path / "current.json")
    after = snapshot("today")
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def fetch(current):
        calls.append(current)
        started.set()
        await release.wait()
        return after

    monkeypatch.setattr(model_catalog, "fetch_catalog", fetch)
    service = ModelCatalogService(tmp_path, auto_update=True)
    await service.start()
    await asyncio.wait_for(started.wait(), timeout=2)
    assert service.view().version == before.version
    manual = asyncio.create_task(service.refresh())
    cancelled = asyncio.create_task(service.refresh())
    await asyncio.sleep(0)
    cancelled.cancel()
    release.set()
    await manual
    assert cancelled.cancelled() and calls == [before]
    assert service.view().version == after.version
    await service.shutdown()
    reboot = ModelCatalogService(tmp_path, auto_update=True)
    await reboot.start()
    await asyncio.sleep(0)
    assert calls == [before]
    await reboot.refresh()
    assert calls == [before, after]
    await reboot.shutdown()
