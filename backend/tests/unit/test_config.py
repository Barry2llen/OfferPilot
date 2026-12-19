from pathlib import Path

import pytest
from pydantic import ValidationError
from ruamel.yaml import YAML

from agent.compaction import DefaultContextBudgetPolicy
from schemas.config import (
    Config,
    ContextCompactionConfig,
    CorsConfig,
    PostgreSQLDatabaseConfig,
    SQLiteDatabaseConfig,
    load_config,
)
from schemas.model_provider import ModelProvider
from schemas.model_selection import ModelSelection


def test_compaction_budget_preserves_defaults_and_old_config() -> None:
    settings = Config.model_validate(
        {
            "context_compaction": {
                "keep_recent_turns": 4,
                "tool_result_max_characters": 1,
            }
        }
    ).context_compaction
    assert settings.summary_token_cap is None
    assert settings.tool_result_max_characters == 1
    model = ModelSelection(
        provider=ModelProvider(provider="OpenAI", name="test"), model_name="test"
    )
    budget = DefaultContextBudgetPolicy(settings).resolve(model)
    assert budget.reserved_output_tokens == 20_000
    assert (
        budget.available_input_tokens,
        budget.trigger_input_tokens,
    ) == (98_000, 83_300)

    policy = DefaultContextBudgetPolicy(
        ContextCompactionConfig(model_context_windows={"test": 40_000})
    )
    budget = policy.resolve(model)
    assert (
        budget.available_input_tokens,
        budget.trigger_input_tokens,
    ) == (10_000, 8_500)
    explicit = model.model_copy(
        update={"extra_params": {"max_completion_tokens": 24_000}}
    )
    budget = policy.resolve(explicit)
    assert (budget.reserved_output_tokens, budget.available_input_tokens) == (
        24_000,
        6_000,
    )


@pytest.mark.parametrize(
    "settings",
    [
        {"trigger_input_ratio": 1.0},
        {"summary_base_tokens": 0},
        {"summary_token_cap": False},
        {"summary_max_tokens": 0},
        {"summary_max_tokens": 1.5},
        {"summary_max_tokens": True},
        {"default_max_context_tokens": 30_001},
        {"reserved_output_tokens": -1},
    ],
)
def test_invalid_compaction_settings_are_rejected(settings: dict) -> None:
    with pytest.raises(ValidationError):
        ContextCompactionConfig.model_validate(settings)


def test_resolving_small_window_and_invalid_explicit_limit_fails_clearly() -> None:
    model = ModelSelection(
        provider=ModelProvider(provider="OpenAI", name="test"), model_name="tiny"
    )
    policy = DefaultContextBudgetPolicy(
        ContextCompactionConfig(model_context_windows={"tiny": 30_001})
    )
    with pytest.raises(ValueError, match="positive input trigger"):
        policy.resolve(model)
    for invalid in (0, -1, True):
        selection = model.model_copy(update={"extra_params": {"max_tokens": invalid}})
        with pytest.raises(ValueError, match="positive integer"):
            policy.resolve(selection)


def test_load_config_reports_invalid_compaction_config(workspace_tmp_dir: Path) -> None:
    config_path = workspace_tmp_dir / "invalid-compaction.yaml"
    config_path.write_text(
        "context_compaction:\n  trigger_input_ratio: 1.0\n", encoding="utf-8"
    )
    with pytest.raises(ValidationError, match="trigger_input_ratio"):
        load_config(str(config_path))


def test_config_fallback_preserves_offline_catalog(workspace_tmp_dir: Path) -> None:
    path = workspace_tmp_dir / "offline.yaml"
    path.write_text(
        "graph_recursion_limit: 0\n"
        "model_catalog:\n  auto_update: false\n  cache_dir: custom-catalog\n",
        encoding="utf-8",
    )
    settings = load_config(str(path))
    assert settings.graph_recursion_limit == Config().graph_recursion_limit
    assert not settings.model_catalog.auto_update
    assert settings.model_catalog.cache_dir == Path("custom-catalog")


def test_invalid_catalog_is_not_silently_enabled(workspace_tmp_dir: Path) -> None:
    path = workspace_tmp_dir / "invalid-catalog.yaml"
    path.write_text(
        "graph_recursion_limit: 0\nmodel_catalog:\n  auto_update: invalid\n",
        encoding="utf-8",
    )
    with pytest.raises(ValidationError, match="auto_update"):
        load_config(str(path))


def test_config_validation_rejects_mixed_database_fields() -> None:
    wrong_config = {
        "database": {
            "type": "postgresql",
            "path": "./data/offer_pilot.db",
        }
    }

    with pytest.raises(ValidationError):
        Config.model_validate(wrong_config)


def test_default_config_uses_sqlite() -> None:
    config = Config()
    assert isinstance(config.database, SQLiteDatabaseConfig)
    assert config.database.type == "sqlite"
    assert config.database.path == "./data/offer_pilot.db"
    assert config.resume_upload_dir == "./data/resumes"
    assert config.chat_file_upload_dir == "./data/chat_files"
    assert config.graph_recursion_limit == 100
    assert isinstance(config.cors, CorsConfig)
    assert config.cors.allow_origins == ("*",)
    assert config.cors.allow_methods == ("*",)
    assert config.cors.allow_headers == ("*",)
    assert config.cors.allow_credentials is False


def test_config_loads_example(sample_config: Config) -> None:
    assert isinstance(sample_config.database, SQLiteDatabaseConfig)
    assert sample_config.database.type == "sqlite"
    assert sample_config.database.path == "./data/offer_pilot.db"
    assert sample_config.resume_upload_dir == "./data/resumes"
    assert sample_config.chat_file_upload_dir == "./data/chat_files"
    assert sample_config.graph_recursion_limit == 100
    assert sample_config.cors.allow_origins == ("*",)


def test_config_is_hashable() -> None:
    config = Config()

    assert isinstance(hash(config), int)
    assert {config: "cached"}[Config()] == "cached"


def test_config_validation_rejects_invalid_graph_recursion_limit() -> None:
    with pytest.raises(ValidationError):
        Config(graph_recursion_limit=0)


def test_load_config_parses_graph_recursion_limit(
    workspace_tmp_dir: Path,
    yaml_loader: YAML,
) -> None:
    config_path = workspace_tmp_dir / "graph-recursion-limit.yaml"
    with config_path.open("w", encoding="utf-8") as file:
        yaml_loader.dump({"graph_recursion_limit": 250}, file)

    load_config.cache_clear()
    try:
        config = load_config(str(config_path))
    finally:
        load_config.cache_clear()

    assert config.graph_recursion_limit == 250


def test_postgresql_config_parses_correctly() -> None:
    config = Config.model_validate(
        {
            "database": {
                "type": "postgresql",
                "host": "127.0.0.1",
                "port": 5432,
                "database": "offer_pilot",
                "user": "postgres",
                "password": "secret",
            }
        }
    )

    assert isinstance(config.database, PostgreSQLDatabaseConfig)
    assert config.database.driver == "psycopg"
    assert config.database.host == "127.0.0.1"


@pytest.mark.parametrize(
    ("filename", "payload"),
    [
        (
            "root-config.yaml",
            {
                "database": {
                    "type": "sqlite",
                    "path": "./data/root.db",
                }
            },
        ),
        (
            "legacy-config.yaml",
            {
                "offer_pilot": {
                    "database": {
                        "type": "sqlite",
                        "path": "./data/legacy.db",
                    }
                }
            },
        ),
    ],
)
def test_load_config_supports_root_and_legacy_shapes(
    workspace_tmp_dir: Path,
    yaml_loader: YAML,
    filename: str,
    payload: dict,
) -> None:
    config_path = workspace_tmp_dir / filename
    with config_path.open("w", encoding="utf-8") as file:
        yaml_loader.dump(payload, file)

    load_config.cache_clear()
    try:
        config = load_config(str(config_path))
    finally:
        load_config.cache_clear()

    assert isinstance(config.database, SQLiteDatabaseConfig)
    assert config.database.path in {"./data/root.db", "./data/legacy.db"}
