import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import cast
from uuid import uuid4

import mlflow
import pytest
from alembic import command
from docchat_core.database import SessionFactory, create_engine, create_session_factory
from docchat_core.embedding import EmbeddingClient
from docchat_core.index import ChunkIndex
from docchat_core.migrate import alembic_config
from docchat_core.settings import CoreSettings
from docchat_core.storage import FileStorage
from pydantic import PostgresDsn
from qdrant_client import AsyncQdrantClient
from sqlalchemy import text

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
