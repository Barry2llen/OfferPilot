import asyncio
import shutil
from collections.abc import Iterator
from io import BytesIO
from pathlib import Path
from uuid import uuid4

import pytest
from dotenv import load_dotenv
from langchain_core.tools import BaseTool
from PIL import Image
from ruamel.yaml import YAML

from db.engine import AsyncDatabaseManager, DatabaseManager
from schemas.config import Config, ModelCatalogConfig, SQLiteDatabaseConfig

load_dotenv(Path.cwd() / ".env", override=False)


@pytest.fixture
def screenshot_png() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (20, 10), "white").save(stream, format="PNG")
    return stream.getvalue()


@pytest.fixture
def workspace_tmp_dir() -> Iterator[Path]:
    base_dir = Path("dev") / "test-tmp"
    base_dir.mkdir(parents=True, exist_ok=True)
    path = base_dir / uuid4().hex
    path.mkdir(parents=True, exist_ok=True)
    try:
        yield path
    finally:
        shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def yaml_loader() -> YAML:
    yaml = YAML()
    yaml.indent(mapping=2, sequence=4, offset=2)
    return yaml


@pytest.fixture
def sample_config(yaml_loader: YAML) -> Config:
    with open("config.example.yaml", "r", encoding="utf-8") as file:
        config = yaml_loader.load(file)
    return Config(**config)


@pytest.fixture
def temporary_sqlite_path(workspace_tmp_dir: Path) -> Path:
    return workspace_tmp_dir / "offer_pilot_test.db"


@pytest.fixture
def temporary_sqlite_config(temporary_sqlite_path: Path) -> SQLiteDatabaseConfig:
    return SQLiteDatabaseConfig(path=str(temporary_sqlite_path))


@pytest.fixture
def temporary_resume_upload_dir(workspace_tmp_dir: Path) -> Path:
    return workspace_tmp_dir / "resumes"


@pytest.fixture
def temporary_chat_file_upload_dir(workspace_tmp_dir: Path) -> Path:
    return workspace_tmp_dir / "chat-files"


@pytest.fixture
def temporary_app_config(
    temporary_sqlite_config: SQLiteDatabaseConfig,
    temporary_resume_upload_dir: Path,
    temporary_chat_file_upload_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Config:
    async def empty_mcp_search_tools() -> list[BaseTool]:
        return []

    monkeypatch.setattr(
        "agent.mcps.web_search.get_web_search_mcp_tools", empty_mcp_search_tools
    )
    return Config(
        database=temporary_sqlite_config,
        model_catalog=ModelCatalogConfig(
            auto_update=False, cache_dir=temporary_resume_upload_dir.parent / "catalog"
        ),
        resume_upload_dir=str(temporary_resume_upload_dir),
        chat_file_upload_dir=str(temporary_chat_file_upload_dir),
    )


@pytest.fixture
def temporary_database_manager(
    temporary_sqlite_config: SQLiteDatabaseConfig,
) -> Iterator[DatabaseManager]:
    manager = DatabaseManager(temporary_sqlite_config)
    try:
        yield manager
    finally:
        manager.dispose()


@pytest.fixture
def temporary_async_database_manager(
    temporary_sqlite_config: SQLiteDatabaseConfig,
) -> Iterator[AsyncDatabaseManager]:
    manager = AsyncDatabaseManager(temporary_sqlite_config)
    try:
        yield manager
    finally:
        asyncio.run(manager.dispose())


@pytest.fixture(autouse=True)
def offline_model_discovery(request, monkeypatch):
    """Keep saved test connections (including dummy credentials) entirely offline."""
    if request.path.parent.name == "unit":
        import httpx

        original = httpx.AsyncHTTPTransport.handle_async_request

        async def transport(self, req):
            if req.method == "GET" and "models" in req.url.path.split("/"):
                return httpx.Response(503, request=req)
            return await original(self, req)

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", transport)


@pytest.fixture(autouse=True)
def offline_handoffs(request, monkeypatch):
    """Ordinary context tests use controlled models or explicitly mocked transports."""
    if request.path.parent.name == "unit" and request.path.name.startswith(
        ("test_context", "test_handoff", "test_chat_runs")
    ):
        import httpx

        async def block(*args, **kwargs):
            pytest.fail("Unexpected outbound HTTP in offline handoff test")

        monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", block)
