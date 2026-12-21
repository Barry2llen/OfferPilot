import json

import pytest
from fastapi.testclient import TestClient

from main import create_app
from schemas.config import Config, ContextCompactionConfig


@pytest.fixture(autouse=True)
def isolate_provider_routes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("utils.model_connection.load_dotenv", lambda **_: None)
    for name in ("OPENAI_API_BASE", "OPENAI_BASE_URL", "DEEPSEEK_API_BASE"):
        monkeypatch.delenv(name, raising=False)


def test_model_provider_api_crud_and_api_key_masking(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        created = client.post(
            "/model-providers",
            json={
                "provider": "OpenAI",
                "name": "default-openai",
                "api_key": "secret-key",
            },
        )
        duplicate = client.post(
            "/model-providers",
            json={
                "provider": "OpenAI",
                "name": "default-openai",
            },
        )
        listed = client.get("/model-providers")
        detail = client.get("/model-providers/default-openai")
        updated = client.put(
            "/model-providers/default-openai",
            json={
                "provider": "OpenAI Compatible",
                "base_url": "https://compatible.example.com/v1",
            },
        )
        cleared_key = client.put(
            "/model-providers/default-openai",
            json={"api_key": None},
        )
        deleted = client.delete("/model-providers/default-openai")
        missing = client.get("/model-providers/default-openai")

    assert created.status_code == 200
    assert created.json() == {
        "provider": "OpenAI",
        "builtin_provider_id": "openai",
        "name": "default-openai",
        "base_url": None,
        "has_api_key": True,
    }
    assert "api_key" not in created.json()
    assert duplicate.status_code == 409
    assert listed.status_code == 200
    assert [item["name"] for item in listed.json()] == ["default-openai"]
    assert detail.status_code == 200
    assert updated.status_code == 200
    assert updated.json()["provider"] == "OpenAI Compatible"
    assert updated.json()["base_url"] == "https://compatible.example.com/v1"
    assert updated.json()["has_api_key"] is True
    assert cleared_key.status_code == 200
    assert cleared_key.json()["has_api_key"] is False
    assert deleted.status_code == 204
    assert missing.status_code == 404


def test_catalog_preferences_leave_connection_and_models_intact(
    temporary_app_config: Config,
) -> None:
    from db.repositories import ModelSelectionRepository
    from services.model_selection_service import ModelSelectionService
    from utils.model_connection import resolve_model_connection

    app = create_app(temporary_app_config)
    path = "/model-providers/gateway"
    url = "https://gateway.example/v1"
    with TestClient(app) as client:
        result = client.post(
            "/model-providers",
            json={
                "name": "gateway",
                "provider": "OpenAI Compatible",
                "api_key": "dummy-token",
                "catalog_provider_id": "alibaba-cn",
            },
        )
        assert result.json()["catalog_provider_id"] == "alibaba-cn"
        assert (
            client.put(path, json={"base_url": url}).json()["catalog_provider_id"]
            == "alibaba-cn"
        )
        saved = client.post(
            "/model-selections",
            json={"provider_name": "gateway", "model_name": "Team/Chat:test"},
        )
        assert saved.json()["provider"]["catalog_provider_id"] == "alibaba-cn"
        assert (
            client.put(path, json={"catalog_provider_id": "bad-id"}).status_code == 422
        )
        assert (
            client.put(path, json={"catalog_provider_id": "openrouter"}).status_code
            == 200
        )
        item = client.get("/model-selections").json()[0]
        assert item["provider"]["catalog_provider_id"] == "openrouter"
        assert "dummy-token" not in json.dumps(item)
        assert item["model_name"] == "Team/Chat:test"
    with TestClient(create_app(temporary_app_config)) as client:
        assert client.get(path).json()["catalog_provider_id"] == "openrouter"
        result = client.put(path, json={"catalog_provider_id": None})
        assert result.json() == {
            "provider": "OpenAI Compatible",
            "builtin_provider_id": None,
            "name": "gateway",
            "has_api_key": True,
            "base_url": url,
        }
        assert (
            "catalog_provider_id"
            not in client.get("/model-selections").json()[0]["provider"]
        )
        with client.app.state.database.session_scope() as session:
            selection = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(item["id"])
            assert selection and selection.model_name == "Team/Chat:test"
            connection = resolve_model_connection(selection)
            assert (connection.base_url, connection.api_key) == (url, "dummy-token")


def test_provider_route_uses_effective_endpoint_without_exposing_environment(
    temporary_app_config: Config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://private-gateway.invalid/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "not-for-the-client")
    with TestClient(create_app(temporary_app_config)) as client:
        created = client.post(
            "/model-providers",
            json={
                "name": "gateway",
                "provider": "OpenAI",
                "catalog_provider_id": "openai",
            },
        ).json()
        assert created["base_url"] is None
        assert created["builtin_provider_id"] is None
        assert created["catalog_provider_id"] == "openai"
        assert created["has_api_key"] is False
        assert client.get("/model-providers").json() == [created]
        nested = client.post(
            "/model-selections", json={"provider_name": "gateway", "model_name": "test"}
        ).json()["provider"]
        assert nested == created
        assert "private-gateway" not in json.dumps(nested)
        assert "not-for-the-client" not in json.dumps(nested)
        monkeypatch.delenv("OPENAI_BASE_URL")
        assert (
            client.get("/model-providers/gateway").json()["builtin_provider_id"]
            == "openai"
        )
        assert (
            client.get("/model-selections").json()[0]["provider"]["builtin_provider_id"]
            == "openai"
        )


@pytest.mark.parametrize(
    ("provider", "url", "expected"),
    [
        ("DeepSeek", "https://api.deepseek.com", "deepseek"),
        ("DeepSeek", "https://API.DEEPSEEK.COM:443/v1/", "deepseek"),
        ("DeepSeek", "https://api.deepseek.com/proxy", None),
        ("OpenAI Compatible", "https://openrouter.ai:443/api/v1/", "openrouter"),
        ("OpenAI Compatible", "https://openrouter.ai@private.invalid/api/v1", None),
        ("OpenAI Compatible", "https://gateway.example/v1", None),
    ],
)
def test_provider_preset_is_not_the_catalog_preference(
    temporary_app_config: Config, provider: str, url: str, expected: str | None
) -> None:
    with TestClient(create_app(temporary_app_config)) as client:
        created = client.post(
            "/model-providers",
            json={
                "name": "test",
                "provider": provider,
                "base_url": url,
                "catalog_provider_id": "openrouter",
            },
        ).json()
        assert created["builtin_provider_id"] == expected
        assert created["catalog_provider_id"] == "openrouter"
        updated = client.put(
            "/model-providers/test", json={"catalog_provider_id": None}
        ).json()
        assert updated["builtin_provider_id"] == expected
        assert updated["base_url"] == url
        assert "catalog_provider_id" not in updated


def test_model_selection_api_crud_and_provider_reference_conflict(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        provider = client.post(
            "/model-providers",
            json={
                "provider": "OpenAI",
                "name": "default-openai",
            },
        )
        created = client.post(
            "/model-selections",
            json={
                "provider_name": "default-openai",
                "model_name": "gpt-4o-mini",
                "supports_image_input": True,
            },
        )
        duplicate = client.post(
            "/model-selections",
            json={
                "provider_name": "default-openai",
                "model_name": "gpt-4o-mini",
            },
        )
        referenced_delete = client.delete("/model-providers/default-openai")
        listed = client.get("/model-selections")
        detail = client.get(f"/model-selections/{created.json()['id']}")
        updated = client.put(
            f"/model-selections/{created.json()['id']}",
            json={
                "model_name": "gpt-4.1",
                "supports_image_input": False,
            },
        )
        deleted = client.delete(f"/model-selections/{created.json()['id']}")
        provider_deleted = client.delete("/model-providers/default-openai")
        missing_provider = client.post(
            "/model-selections",
            json={
                "provider_name": "missing-provider",
                "model_name": "gpt-4o-mini",
            },
        )

    assert provider.status_code == 200
    assert created.status_code == 200
    assert created.json()["provider"]["name"] == "default-openai"
    assert created.json()["supports_image_input"] is True
    assert duplicate.status_code == 409
    assert referenced_delete.status_code == 409
    assert listed.status_code == 200
    assert len(listed.json()) == 1
    assert detail.status_code == 200
    assert updated.status_code == 200
    assert updated.json()["model_name"] == "gpt-4.1"
    assert updated.json()["supports_image_input"] is False
    assert deleted.status_code == 204
    assert provider_deleted.status_code == 204
    assert missing_provider.status_code == 404


def test_model_display_name_is_independent_of_the_provider_model_id(
    temporary_app_config: Config,
) -> None:
    identity = {"provider_name": "default", "model_name": "Team/GPT:Free"}
    with TestClient(create_app(temporary_app_config)) as client:
        client.post("/model-providers", json={"provider": "OpenAI", "name": "default"})
        created = client.post(
            "/model-selections", json={**identity, "display_name": "  写作助手  "}
        ).json()
        assert created["display_name"] == "写作助手"
        path = f"/model-selections/{created['id']}"
        duplicate = client.post(
            "/model-selections", json={**identity, "display_name": "Another label"}
        )
        assert duplicate.status_code == 409

    with TestClient(create_app(temporary_app_config)) as client:
        assert client.get("/model-selections").json()[0]["display_name"] == "写作助手"
        assert client.put(path, json=identity).json()["display_name"] == "写作助手"
        for clear in (None, "   "):
            renamed = client.put(path, json={"display_name": "Editor"}).json()
            assert renamed["model_name"] == "Team/GPT:Free"
            assert client.get(path).json()["display_name"] == "Editor"
            assert (
                client.put(path, json={"display_name": clear}).json()["display_name"]
                is None
            )
        assert client.put(path, json={"display_name": "a" * 256}).status_code == 422
        assert client.get(path).json()["model_name"] == "Team/GPT:Free"


def test_model_selection_api_returns_resolved_context_window(
    temporary_app_config: Config,
) -> None:
    config = temporary_app_config.model_copy(
        update={
            "context_compaction": ContextCompactionConfig(
                model_context_windows={"OpenAI:gpt-4o-mini": 64_000},
            )
        }
    )
    app = create_app(config)

    with TestClient(app) as client:
        client.post(
            "/model-providers",
            json={"provider": "OpenAI", "name": "default-openai"},
        )
        selection = client.post(
            "/model-selections",
            json={
                "provider_name": "default-openai",
                "model_name": "gpt-4o-mini",
            },
        )
        listed = client.get("/model-selections")

    assert selection.status_code == 200
    assert selection.json()["context_window_tokens"] == 64_000
    assert listed.status_code == 200
    assert listed.json()[0]["context_window_tokens"] == 64_000


def test_context_compaction_settings_follow_current_or_use_selected_model(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        client.post(
            "/model-providers",
            json={"provider": "OpenAI", "name": "default-openai"},
        )
        selection = client.post(
            "/model-selections",
            json={
                "provider_name": "default-openai",
                "model_name": "gpt-4o-mini",
            },
        )
        initial = client.get("/context-compaction-settings")
        updated = client.patch(
            "/context-compaction-settings",
            json={"model_selection_id": selection.json()["id"]},
        )
        toggled = client.patch(
            "/context-compaction-settings",
            json={"auto_compact": False, "current_turn": False},
        )
        assert toggled.json() == {
            **updated.json(),
            "auto_compact": False,
            "current_turn": False,
        }
        for invalid_switch in (None, 0, "false"):
            assert (
                client.patch(
                    "/context-compaction-settings",
                    json={"auto_compact": invalid_switch},
                ).status_code
                == 422
            )
        cleared = client.patch(
            "/context-compaction-settings",
            json={"model_selection_id": None},
        )
        invalid = client.patch(
            "/context-compaction-settings",
            json={"model_selection_id": 999},
        )

    assert initial.status_code == 200
    assert initial.json() == {
        "model_selection_id": None,
        "enabled": True,
        "auto_compact": True,
        "historical_attachments": True,
        "historical_tool_results": True,
        "current_turn": True,
        "summary_repair": True,
    }
    assert updated.status_code == 200
    assert updated.json()["model_selection_id"] == selection.json()["id"]
    assert cleared.status_code == 200
    assert cleared.json() == {
        **initial.json(),
        "auto_compact": False,
        "current_turn": False,
    }
    assert invalid.status_code == 404


def test_model_provider_api_accepts_deepseek(
    temporary_app_config: Config,
) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        created = client.post(
            "/model-providers",
            json={
                "provider": "DeepSeek",
                "name": "default-deepseek",
                "api_key": "sk-deepseek",
            },
        )

    assert created.status_code == 200
    assert created.json() == {
        "provider": "DeepSeek",
        "builtin_provider_id": "deepseek",
        "name": "default-deepseek",
        "base_url": None,
        "has_api_key": True,
    }


def test_model_config_openapi_metadata(temporary_app_config: Config) -> None:
    app = create_app(temporary_app_config)

    with TestClient(app) as client:
        response = client.get("/openapi.json")

    assert response.status_code == 200
    payload = response.json()
    assert "/model-providers" in payload["paths"]
    assert "/model-selections" in payload["paths"]
    assert "/context-compaction-settings" in payload["paths"]
    assert (
        payload["paths"]["/model-providers"]["post"]["summary"]
        == "Create a model provider"
    )
    assert (
        payload["paths"]["/model-selections"]["post"]["summary"]
        == "Create a model selection"
    )
    selection_properties = payload["components"]["schemas"]["ModelSelectionResponse"][
        "properties"
    ]
    assert selection_properties["context_window_tokens"]["deprecated"] is True
    assert "model ID" in selection_properties["model_name"]["description"]
    assert "UI label" in selection_properties["display_name"]["description"]
    assert selection_properties["capacity"]["$ref"].endswith("/ModelCapacityResponse")
    source_fields = payload["components"]["schemas"]["CapacitySource"]["properties"]
    assert "Models.dev" in source_fields["kind"]["description"]
    assert "fetched_at" in source_fields["updated_at"]["description"]
    assert "/model-selections/{selection_id}/capacity/refresh" in payload["paths"]
    discovery = payload["paths"]["/model-providers/discover"]["post"]["requestBody"]
    assert not discovery.get("required")
    assert {"$ref": "#/components/schemas/DiscoveryRequest"} in discovery["content"][
        "application/json"
    ]["schema"]["anyOf"]
    assert (
        "catalog_model" in selection_properties
        and "max_output_tokens_override" in selection_properties
    )
    assert selection_properties["metadata"]["$ref"].endswith("/ModelMetadataResponse")
    assert "ModelProviderResponse" in payload["components"]["schemas"]
    provider_schema = payload["components"]["schemas"]["ModelProviderResponse"]
    assert (
        "effective provider route"
        in provider_schema["properties"]["builtin_provider_id"]["description"]
    )
    assert (
        "incompatible"
        in payload["paths"]["/model-providers/{provider_name}"]["put"]["responses"][
            "422"
        ]["description"]
    )
    for path, method in (
        ("/model-selections", "post"),
        ("/model-selections/{selection_id}", "put"),
    ):
        operation = payload["paths"][path][method]
        assert "credentials" in operation["responses"]["422"]["description"]
        assert "null" in operation["description"]
    for name in ("ModelSelectionCreate", "ModelSelectionUpdate"):
        properties = payload["components"]["schemas"][name]["properties"]
        assert "model ID" in properties["model_name"]["description"]
        assert "omit" in properties["display_name"]["description"]
        assert "camelCase" in properties["extra_params"]["description"]
        assert (
            "chat_completions_output_limit_field"
            in properties["extra_params"]["description"]
        )
        assert "provider default" in properties["thinking"]["description"]
    assert "DeepSeek" in json.dumps(
        payload["components"]["schemas"]["ModelProviderCreate"],
        ensure_ascii=False,
    )
    assert (
        "Whether an API key is configured"
        in payload["components"]["schemas"]["ModelProviderResponse"]["properties"][
            "has_api_key"
        ]["description"]
    )


def test_compatible_chat_limit_field_is_saved_and_validated(
    temporary_app_config: Config,
) -> None:
    field = "chat_completions_output_limit_field"
    with TestClient(create_app(temporary_app_config)) as client:
        for provider in ("OpenAI", "OpenAI Compatible"):
            response = client.post(
                "/model-providers", json={"name": provider, "provider": provider}
            )
            assert response.status_code == 200
        model = {"model_name": "local-model", "extra_params": {field: "max_tokens"}}
        invalid_provider = client.post(
            "/model-selections", json={**model, "provider_name": "OpenAI"}
        )
        assert invalid_provider.status_code == 422
        saved = client.post(
            "/model-selections", json={**model, "provider_name": "OpenAI Compatible"}
        )
        assert saved.status_code == 200
        assert saved.json()["extra_params"] == {field: "max_tokens"}
        invalid = client.put(
            f"/model-selections/{saved.json()['id']}",
            json={"extra_params": {field: "max_output_tokens"}},
            headers={"Accept-Language": "zh-CN"},
        )
        assert invalid.status_code == 422
        assert invalid.headers["Content-Language"] == "zh-CN"
        assert "必须为 max_tokens 或 max_completion_tokens" in invalid.json()["detail"]


@pytest.mark.parametrize(
    "options",
    [
        {"api_mode": "responses"},
        {"thinking": {"type": "effort", "value": "high"}},
        {"thinking": {"type": "effort", "value": None}},
        {"extra_params": {"logit_bias": {"1": 0.5}}},
    ],
)
@pytest.mark.parametrize("locale", ["zh-CN", "en-US"])
def test_provider_type_change_preserves_linked_selections_when_incompatible(
    temporary_app_config: Config, options: dict, locale: str
) -> None:
    with TestClient(create_app(temporary_app_config)) as client:
        client.post(
            "/model-providers",
            json={"name": "test", "provider": "OpenAI", "api_key": "original-key"},
        )
        client.post(
            "/model-selections", json={"provider_name": "test", "model_name": "plain"}
        )
        configured = client.post(
            "/model-selections",
            json={"provider_name": "test", "model_name": "configured", **options},
        )
        assert configured.status_code == 200
        rejected = client.put(
            "/model-providers/test",
            json={"provider": "Google", "api_key": None},
            headers={"Accept-Language": locale},
        )
        assert rejected.status_code == 422
        assert rejected.headers["Content-Language"] == locale
        expected = "不兼容" if locale == "zh-CN" else "incompatible"
        assert expected in rejected.json()["detail"]
        provider = client.get("/model-providers/test").json()
        assert provider["provider"] == "OpenAI"
        assert provider["has_api_key"] is True
        listed = client.get("/model-selections")
        assert listed.status_code == 200
        assert len(listed.json()) == 2
        assert all(row["provider"]["provider"] == "OpenAI" for row in listed.json())
        selection_url = f"/model-selections/{configured.json()['id']}"
        assert client.get(selection_url).json() == configured.json()
        repaired = client.put(
            selection_url,
            json={"api_mode": "auto", "thinking": None, "extra_params": {}},
        )
        assert repaired.status_code == 200
        switched = client.put("/model-providers/test", json={"provider": "Google"})
        assert switched.status_code == 200
        listed = client.get("/model-selections")
        assert listed.status_code == 200
        assert all(row["provider"]["provider"] == "Google" for row in listed.json())


@pytest.mark.parametrize("explicit_null", [False, True])
def test_provider_type_change_preserves_unconfigured_thinking(
    temporary_app_config: Config,
    explicit_null: bool,
) -> None:
    with TestClient(create_app(temporary_app_config)) as client:
        client.post("/model-providers", json={"name": "test", "provider": "Anthropic"})
        created = client.post(
            "/model-selections",
            json={
                "provider_name": "test",
                "model_name": "model",
                **({"thinking": None} if explicit_null else {}),
            },
        )
        assert created.status_code == 200
        selection_url = f"/model-selections/{created.json()['id']}"
        saved = client.put(selection_url, json={"thinking": None})
        assert saved.status_code == 200
        assert saved.json()["thinking"] is None
        switched = client.put("/model-providers/test", json={"provider": "Google"})
        assert switched.status_code == 200
        detail = client.get(selection_url)
        assert detail.status_code == 200
        assert detail.json()["provider"]["provider"] == "Google"
        assert detail.json()["thinking"] is None


def test_compatible_provider_type_change_preserves_model_options(
    temporary_app_config: Config,
) -> None:
    with TestClient(create_app(temporary_app_config)) as client:
        client.post("/model-providers", json={"name": "test", "provider": "OpenAI"})
        options = {
            "api_mode": "responses",
            "thinking": {"type": "effort", "value": "high"},
            "extra_params": {"top_p": 0.7},
        }
        created = client.post(
            "/model-selections",
            json={"provider_name": "test", "model_name": "model", **options},
        )
        switched = client.put(
            "/model-providers/test", json={"provider": "OpenAI Compatible"}
        )
        assert switched.status_code == 200
        detail = client.get(f"/model-selections/{created.json()['id']}")
        assert detail.status_code == 200
        assert detail.json()["provider"]["provider"] == "OpenAI Compatible"
        for key in options:
            assert detail.json()[key] == created.json()[key]
