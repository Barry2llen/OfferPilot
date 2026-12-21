import asyncio
import os
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import pytest
from sqlalchemy import event, text
from sqlalchemy.schema import CreateSchema, DropSchema

from agent.checkpointers import DatabaseCheckpointer
from db.engine import (
    AsyncDatabaseManager,
    DatabaseManager,
    build_async_database_url,
    build_database_url,
)
from db.repositories import ModelSelectionRepository
from exceptions import DatabaseConfigurationError
from schemas.config import PostgreSQLDatabaseConfig, SQLiteDatabaseConfig
from schemas.model_capacity import CapacityDiscovery, CapacityLimits
from schemas.model_metadata import CatalogLink
from services.model_selection_service import ModelSelectionService
from tests.context_trace import stage, trace_checkpoint


def test_build_database_url_for_sqlite(
    temporary_sqlite_config: SQLiteDatabaseConfig,
) -> None:
    assert build_database_url(temporary_sqlite_config).endswith(
        temporary_sqlite_config.path.replace("\\", "/")
    )


def test_build_database_url_for_postgresql() -> None:
    config = PostgreSQLDatabaseConfig(
        host="db.example.com",
        port=5432,
        database="offer_pilot",
        user="postgres",
        password="secret",
    )

    assert (
        build_database_url(config)
        == "postgresql+psycopg://postgres:secret@db.example.com:5432/offer_pilot"
    )


def test_build_async_database_url_for_sqlite(
    temporary_sqlite_config: SQLiteDatabaseConfig,
) -> None:
    assert build_async_database_url(temporary_sqlite_config).startswith(
        "sqlite+aiosqlite:///"
    )


def test_build_async_database_url_for_postgresql() -> None:
    config = PostgreSQLDatabaseConfig(
        host="db.example.com",
        port=5432,
        database="offer_pilot",
        user="postgres",
        password="secret",
    )

    assert (
        build_async_database_url(config)
        == "postgresql+psycopg://postgres:secret@db.example.com:5432/offer_pilot"
    )


def test_build_database_url_rejects_unsupported_config_type() -> None:
    with pytest.raises(DatabaseConfigurationError, match="Unsupported database config"):
        build_database_url(object())  # type: ignore[arg-type]


def test_database_manager_is_lazy_and_reuses_factory(
    temporary_sqlite_config: SQLiteDatabaseConfig,
) -> None:
    manager = DatabaseManager(temporary_sqlite_config)
    try:
        assert manager._engine is None
        assert manager._session_factory is None

        engine = manager.get_engine()
        session_factory = manager.get_session_factory()

        assert engine is manager.get_engine()
        assert session_factory is manager.get_session_factory()
    finally:
        manager.dispose()


def test_database_manager_session_scope_and_connection_check(
    temporary_database_manager: DatabaseManager,
) -> None:
    assert temporary_database_manager.check_connection() is True

    with temporary_database_manager.session_scope() as session:
        result = session.execute(text("SELECT 1")).scalar_one()

    assert result == 1


def test_initialize_tables_creates_expected_tables(
    temporary_database_manager: DatabaseManager,
) -> None:
    temporary_database_manager.initialize_tables()

    with temporary_database_manager.session_scope() as session:
        tables = {
            row[0]
            for row in session.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name IN "
                    "('tb_model_provider', 'tb_model_selection', 'tb_context_compaction_settings', 'tb_chat', 'tb_chat_file', 'tb_chat_thread_file', "
                    "'tb_resume', 'tb_resume_extraction', 'tb_job_description_analysis', 'tb_graph_checkpoint', 'tb_graph_checkpoint_blob', "
                    "'tb_graph_checkpoint_write')"
                )
            )
        }

    assert tables == {
        "tb_model_provider",
        "tb_model_selection",
        "tb_context_compaction_settings",
        "tb_chat",
        "tb_chat_file",
        "tb_chat_thread_file",
        "tb_resume",
        "tb_resume_extraction",
        "tb_job_description_analysis",
        "tb_graph_checkpoint",
        "tb_graph_checkpoint_blob",
        "tb_graph_checkpoint_write",
    }


def test_initialize_tables_creates_expected_chat_columns(
    temporary_database_manager: DatabaseManager,
) -> None:
    temporary_database_manager.initialize_tables()

    with temporary_database_manager.session_scope() as session:
        columns = {
            row[1] for row in session.execute(text("PRAGMA table_info('tb_chat')"))
        }

    assert {"id", "title", "messages", "created_at", "updated_at"} <= columns


def test_initialize_tables_creates_expected_model_selection_constraints(
    temporary_database_manager: DatabaseManager,
) -> None:
    temporary_database_manager.initialize_tables()

    with temporary_database_manager.session_scope() as session:
        columns = {
            row[1]
            for row in session.execute(text("PRAGMA table_info('tb_model_selection')"))
        }
        foreign_keys = list(
            session.execute(text("PRAGMA foreign_key_list('tb_model_selection')"))
        )
        unique_indexes = [
            row[1]
            for row in session.execute(text("PRAGMA index_list('tb_model_selection')"))
            if row[2] == 1
        ]
        unique_index_columns = {
            row[2]
            for index_name in unique_indexes
            for row in session.execute(text(f"PRAGMA index_info('{index_name}')"))
        }

    assert {
        "id",
        "provider_name",
        "model_name",
        "display_name",
        "supports_image_input",
    } <= columns
    assert any(
        row[2] == "tb_model_provider" and row[3] == "provider_name" and row[4] == "name"
        for row in foreign_keys
    )
    assert unique_index_columns == {"provider_name", "model_name"}


def test_initialize_tables_accepts_deepseek_model_provider(
    temporary_database_manager: DatabaseManager,
) -> None:
    temporary_database_manager.initialize_tables()

    with temporary_database_manager.session_scope() as session:
        session.execute(
            text(
                "INSERT INTO tb_model_provider (name, provider) "
                "VALUES ('default-deepseek', 'deepseek')"
            )
        )
        provider = session.execute(
            text(
                "SELECT provider FROM tb_model_provider WHERE name = 'default-deepseek'"
            )
        ).scalar_one()

    assert provider == "deepseek"


def test_initialize_tables_creates_expected_resume_columns(
    temporary_database_manager: DatabaseManager,
) -> None:
    temporary_database_manager.initialize_tables()

    with temporary_database_manager.session_scope() as session:
        columns = {
            row[1] for row in session.execute(text("PRAGMA table_info('tb_resume')"))
        }

    assert {
        "id",
        "file_path",
        "upload_time",
        "original_filename",
        "media_type",
    } <= columns


def test_initialize_tables_creates_expected_resume_extraction_columns(
    temporary_database_manager: DatabaseManager,
) -> None:
    temporary_database_manager.initialize_tables()

    with temporary_database_manager.session_scope() as session:
        columns = {
            row[1]
            for row in session.execute(
                text("PRAGMA table_info('tb_resume_extraction')")
            )
        }
        foreign_keys = list(
            session.execute(text("PRAGMA foreign_key_list('tb_resume_extraction')"))
        )

    assert {
        "resume_id",
        "status",
        "raw_text",
        "sections",
        "summary",
        "error_message",
        "model_selection_id",
        "created_at",
        "updated_at",
        "completed_at",
    } <= columns
    assert any(
        row[2] == "tb_resume" and row[3] == "resume_id" and row[4] == "id"
        for row in foreign_keys
    )


def test_initialize_tables_creates_expected_job_description_analysis_columns(
    temporary_database_manager: DatabaseManager,
) -> None:
    temporary_database_manager.initialize_tables()

    with temporary_database_manager.session_scope() as session:
        columns = {
            row[1]
            for row in session.execute(
                text("PRAGMA table_info('tb_job_description_analysis')")
            )
        }
        foreign_keys = list(
            session.execute(
                text("PRAGMA foreign_key_list('tb_job_description_analysis')")
            )
        )

    assert {
        "id",
        "status",
        "source_url",
        "source_image_file_ids",
        "raw_text",
        "result",
        "summary",
        "error_message",
        "model_selection_id",
        "job_title",
        "company_name",
        "primary_location",
        "block_count",
        "fact_count",
        "created_at",
        "updated_at",
        "completed_at",
    } <= columns
    assert any(
        row[2] == "tb_model_selection"
        and row[3] == "model_selection_id"
        and row[4] == "id"
        for row in foreign_keys
    )


def test_database_manager_dispose_reinitializes_engine(
    temporary_sqlite_config: SQLiteDatabaseConfig,
) -> None:
    manager = DatabaseManager(temporary_sqlite_config)
    try:
        first_engine = manager.get_engine()
        manager.dispose()

        second_engine = manager.get_engine()
        assert first_engine is not second_engine
    finally:
        manager.dispose()


def test_async_database_manager_session_scope_and_connection_check(
    temporary_async_database_manager: AsyncDatabaseManager,
) -> None:
    async def run() -> None:
        await temporary_async_database_manager.initialize_tables()
        assert await temporary_async_database_manager.check_connection() is True

        async with temporary_async_database_manager.session_scope() as session:
            result = await session.execute(text("SELECT 1"))
            assert result.scalar_one() == 1

    asyncio.run(run())


def _postgresql_test_config() -> PostgreSQLDatabaseConfig:
    required_env = [
        "TEST_POSTGRES_HOST",
        "TEST_POSTGRES_DATABASE",
        "TEST_POSTGRES_USER",
        "TEST_POSTGRES_PASSWORD",
    ]
    if any(not os.getenv(key) for key in required_env):
        pytest.skip("PostgreSQL integration environment is not configured.")

    return PostgreSQLDatabaseConfig(
        host=os.environ["TEST_POSTGRES_HOST"],
        port=int(os.getenv("TEST_POSTGRES_PORT", "5432")),
        database=os.environ["TEST_POSTGRES_DATABASE"],
        user=os.environ["TEST_POSTGRES_USER"],
        password=os.environ["TEST_POSTGRES_PASSWORD"],
        driver=os.getenv("TEST_POSTGRES_DRIVER", "psycopg"),
    )


def test_postgresql_connection_check_optional() -> None:
    manager = DatabaseManager(_postgresql_test_config())
    try:
        assert manager.check_connection() is True
    finally:
        manager.dispose()


@contextmanager
def _isolated_postgres():
    manager = DatabaseManager(_postgresql_test_config())
    engine = manager.get_engine()
    schema = f"capacity_test_{uuid4().hex}"
    with engine.begin() as connection:
        connection.execute(CreateSchema(schema))
    engine.dispose()

    @event.listens_for(engine, "connect")
    def use_test_schema(raw_connection, _) -> None:
        raw_connection.autocommit = True
        try:
            with raw_connection.cursor() as cursor:
                cursor.execute(f"SET search_path TO {schema}")
        finally:
            raw_connection.autocommit = False

    try:
        yield manager
    finally:
        with engine.begin() as connection:
            connection.execute(DropSchema(schema, cascade=True))
        manager.dispose()


def test_legacy_sqlite_model_configuration_upgrade(
    temporary_database_manager: DatabaseManager,
) -> None:
    manager = temporary_database_manager
    with manager.get_engine().begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE tb_model_provider (name VARCHAR(255) PRIMARY KEY, provider VARCHAR(32) NOT NULL, base_url VARCHAR(255), api_key VARCHAR(255))"
            )
        )
        connection.execute(
            text(
                "INSERT INTO tb_model_provider (name, provider) VALUES ('legacy', 'anthropic')"
            )
        )
        connection.execute(
            text(
                "CREATE TABLE tb_model_selection (id INTEGER PRIMARY KEY, "
                "provider_name VARCHAR(255) NOT NULL REFERENCES tb_model_provider(name), "
                "model_name VARCHAR(255) NOT NULL, supports_image_input BOOLEAN NOT NULL DEFAULT FALSE)"
            )
        )
        connection.execute(
            text(
                "INSERT INTO tb_model_selection (id, provider_name, model_name) VALUES (1, 'legacy', 'model')"
            )
        )
    manager.initialize_tables()
    manager.initialize_tables()
    with manager.get_engine().connect() as connection:
        assert connection.execute(
            text("SELECT name, catalog_provider_id FROM tb_model_provider")
        ).one() == ("legacy", None)
        assert connection.execute(
            text(
                "SELECT model_name, display_name, catalog_model, max_output_tokens_override FROM tb_model_selection"
            )
        ).one() == ("model", None, None, None)


def test_postgresql_upgrades_populated_model_selections_and_refreshes_cache() -> None:
    with _isolated_postgres() as manager:
        engine = manager.get_engine()
        with engine.begin() as connection:
            connection.execute(
                text(
                    "CREATE TABLE tb_model_provider (name VARCHAR(255) PRIMARY KEY, provider VARCHAR(32) NOT NULL, base_url VARCHAR(255), api_key VARCHAR(255))"
                )
            )
            connection.execute(
                text(
                    "CREATE TABLE tb_model_selection (id INTEGER PRIMARY KEY, provider_name VARCHAR(255) NOT NULL REFERENCES tb_model_provider(name), model_name VARCHAR(255) NOT NULL, supports_image_input BOOLEAN NOT NULL DEFAULT FALSE, api_mode VARCHAR(32), thinking JSON, extra_params JSON)"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO tb_model_provider (name, provider) VALUES ('legacy', 'anthropic')"
                )
            )
            connection.execute(
                text(
                    "INSERT INTO tb_model_selection (id, provider_name, model_name) VALUES (1, 'legacy', 'model')"
                )
            )
        manager.initialize_tables()
        manager.initialize_tables()
        with manager.session_scope() as session:
            service = ModelSelectionService(ModelSelectionRepository(session))
            saved = service.get_by_id(1)
            assert saved is not None and saved.model_name == "model"
            assert saved.display_name is None
            assert saved.provider.catalog_provider_id is None
            assert saved.context_window_tokens_override is None
            assert saved.max_input_tokens_override is None
            assert saved.capacity_discovery is None
            assert (
                saved.catalog_model is None and saved.max_output_tokens_override is None
            )
            link = CatalogLink(provider_id="anthropic", model_id="example")
            service.update(
                saved.model_copy(
                    update={
                        "context_window_tokens_override": 144_000,
                        "max_output_tokens_override": 8192,
                        "catalog_model": link,
                        "display_name": "Writer",
                    }
                )
            )
        now = datetime.now(UTC)
        for i in range(2):
            with manager.session_scope() as session:
                service = ModelSelectionService(ModelSelectionRepository(session))
                service.store_discovery(
                    1,
                    CapacityDiscovery(
                        fingerprint="scope",
                        checked_at=now + timedelta(minutes=i),
                        observed_at=now + timedelta(minutes=i),
                        available=True,
                        limits=CapacityLimits(context_window_tokens=180_000 + i),
                    ),
                    lambda _: "scope",
                )
        with manager.session_scope() as session:
            updated = ModelSelectionService(
                ModelSelectionRepository(session)
            ).get_by_id(1)
            assert updated and updated.context_window_tokens_override == 144_000
            assert (
                updated.catalog_model == link
                and updated.max_output_tokens_override == 8192
            )
            assert updated.display_name == "Writer"
            assert updated.max_input_tokens_override is None
            assert updated.capacity_discovery
            assert updated.capacity_discovery.limits.context_window_tokens == 180_001


@pytest.mark.parametrize("postgres", [False, True])
def test_checkpoint_payloads_serialized_once(
    postgres, temporary_database_manager, temporary_async_database_manager
):
    from contextlib import nullcontext

    with (
        _isolated_postgres() if postgres else nullcontext(temporary_database_manager)
    ) as db:
        db.initialize_tables()
        saver = DatabaseCheckpointer(db, temporary_async_database_manager)
        cp = trace_checkpoint("1", stage(0))
        cp["channel_values"] = {
            "messages": stage(0),
            "context_compaction": {
                "status": "pending_auto_compact",
                "revision": 0,
                "messages": [],
            },
        }
        cp["channel_versions"]["context_compaction"] = "1"
        with patch.object(
            saver.serde, "dumps_typed", wraps=saver.serde.dumps_typed
        ) as dumps:
            saved = saver.put(
                {"configurable": {"thread_id": "round5"}},
                cp,
                {"source": "input", "step": 0, "parents": {}},
                cp["channel_versions"],
            )
            assert dumps.call_count == 4
        restored = saver.get(saved)
        assert restored and restored["channel_values"] == cp["channel_values"]
