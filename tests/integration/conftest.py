import asyncio
import socket
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import cast
from uuid import uuid4

import mlflow
import pytest
import uvicorn
from alembic import command
from docchat_core.database import SessionFactory, create_engine, create_session_factory
from docchat_core.embedding import EmbeddingClient
from docchat_core.index import ChunkIndex
from docchat_core.migrate import alembic_config
from docchat_core.settings import CoreSettings
from docchat_core.storage import FileStorage
from docchat_mcp.library import Library
from docchat_mcp.main import create_app
from docchat_mcp.settings import McpSettings
from pydantic import PostgresDsn
from qdrant_client import AsyncQdrantClient
from sqlalchemy import text

from .identity import Identity
from .stubs import StubEmbedder


@pytest.fixture(scope="session", autouse=True)
def settings() -> CoreSettings:
    mlflow.tracing.disable()
    return CoreSettings(mlflow_tracking_uri=None)


@pytest.fixture(scope="session")
async def storage(settings: CoreSettings) -> AsyncIterator[FileStorage]:
    storage = FileStorage(settings.storage_url, settings.storage_timeout_seconds)
    yield storage
    await storage.close()


@pytest.fixture
def embedder() -> StubEmbedder:
    return StubEmbedder()


@pytest.fixture
async def index(settings: CoreSettings, embedder: StubEmbedder) -> AsyncIterator[ChunkIndex]:
    index = ChunkIndex.connect(settings, cast(EmbeddingClient, embedder))
    yield index
    client = AsyncQdrantClient(url=settings.qdrant_url)
    # Only this test's own collections: other test runs may be using the same server.
    for name in index._ready:
        await client.delete_collection(name)
    await client.close()
    await index.close()


@asynccontextmanager
async def temporary_database(settings: CoreSettings) -> AsyncIterator[PostgresDsn]:
    # A separate database, so the running worker's sweep cannot touch test rows.
    name = f"test_{uuid4().hex}"
    admin = create_engine(settings.database_url).execution_options(isolation_level="AUTOCOMMIT")
    async with admin.connect() as connection:
        await connection.execute(text(f"CREATE DATABASE {name}"))
    yield PostgresDsn(str(settings.database_url).rsplit("/", 1)[0] + f"/{name}")
    async with admin.connect() as connection:
        await connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
    await admin.dispose()


@pytest.fixture(scope="session")
async def sessions(settings: CoreSettings) -> AsyncIterator[SessionFactory]:
    async with temporary_database(settings) as database_url:
        with pytest.MonkeyPatch.context() as patch:
            patch.setenv("DATABASE_URL", str(database_url))
            await asyncio.to_thread(command.upgrade, alembic_config(), "head")
            await asyncio.to_thread(command.check, alembic_config())
        engine = create_engine(database_url)
        yield create_session_factory(engine)
        await engine.dispose()


@pytest.fixture
async def empty_database(settings: CoreSettings) -> AsyncIterator[PostgresDsn]:
    async with temporary_database(settings) as database_url:
        yield database_url


@pytest.fixture
async def identity() -> AsyncIterator[Identity]:
    identity = Identity()
    yield identity
    await identity.remove_all()


def database_url(sessions: SessionFactory) -> str:
    url: str = sessions.kw["bind"].url.render_as_string(hide_password=False)
    return url


type StartMcp = Callable[..., Awaitable[str]]


@pytest.fixture
async def start_mcp(
    settings: CoreSettings, sessions: SessionFactory, storage: FileStorage, index: ChunkIndex
) -> AsyncIterator[StartMcp]:
    """Starts MCP servers on free local ports, over the test database and search index."""
    servers: list[tuple[uvicorn.Server, asyncio.Task[None]]] = []

    async def start(**changes: object) -> str:
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        url = f"http://127.0.0.1:{port}/mcp"
        mcp_settings = McpSettings(
            **{
                **settings.model_dump(exclude={"database_url"}),
                "database_url": database_url(sessions),
                "public_url": url,
                **changes,
            }
        )
        app = create_app(mcp_settings, Library(sessions, storage, index))
        server = uvicorn.Server(
            uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        )
        servers.append((server, asyncio.create_task(server.serve())))
        # Uvicorn offers no event to wait on.
        while not server.started:  # noqa: ASYNC110
            await asyncio.sleep(0.02)
        return url

    yield start
    for server, serving in servers:
        server.should_exit = True
        await serving
