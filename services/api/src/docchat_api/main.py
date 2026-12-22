from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from docchat_core.auth import TokenVerifier
from docchat_core.database import create_engine, create_session_factory
from docchat_core.embedding import EmbeddingClient
from docchat_core.events import AnswerEvents, IngestionEvents
from docchat_core.index import ChunkIndex
from docchat_core.queue import create_broker
from docchat_core.storage import FileStorage
from fastapi import FastAPI
from redis.asyncio import Redis

from docchat_api.ai import AiClient
from docchat_api.openapi import describe
from docchat_api.resources import Resources
from docchat_api.routes import conversations, documents, health, search
from docchat_api.settings import ApiSettings

# Room for multipart boundaries and headers around a file of the maximum size.
MULTIPART_OVERHEAD_BYTES = 64 * 1024


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    settings = settings or ApiSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        engine = create_engine(settings.database_url)
        broker = create_broker(settings)
        # The client's own timeout must outlast a blocking wait for events.
        redis = Redis.from_url(
            str(settings.redis_url), socket_timeout=settings.event_poll_seconds * 2
        )
        storage = FileStorage(settings.storage_url, settings.storage_timeout_seconds)
        embedder = EmbeddingClient(settings.embedding_url, settings.embedding_timeout_seconds)
        index = ChunkIndex.connect(settings, embedder)
        ai = AiClient(settings.ai_url, settings.ai_timeout_seconds)
        verifier = TokenVerifier(settings, settings.auth_audience)
        app.state.resources = Resources(
            settings=settings,
            sessions=create_session_factory(engine),
            storage=storage,
            broker=broker,
            events=IngestionEvents(redis),
            index=index,
            answers=AnswerEvents(redis),
            ai=ai,
            verifier=verifier,
        )
        yield
        await verifier.close()
        await ai.close()
        await broker.shutdown()
        await redis.aclose()
        await storage.close()
        await index.close()
        await embedder.close()
        await engine.dispose()

    app = FastAPI(
        title="Document chat API",
        lifespan=lifespan,
        max_body_size=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
    )
    app.include_router(health.router)
    app.include_router(documents.router)
    app.include_router(search.router)
    app.include_router(conversations.router)
    app.openapi = lambda: describe(app)  # type: ignore[method-assign]
    return app
