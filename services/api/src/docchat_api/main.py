from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from docchat_core.database import create_engine, create_session_factory
from docchat_core.events import IngestionEvents
from docchat_core.queue import create_broker
from docchat_core.storage import FileStorage
from fastapi import FastAPI
from redis.asyncio import Redis

from docchat_api.resources import Resources
from docchat_api.routes import documents, health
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
        app.state.resources = Resources(
            settings=settings,
            sessions=create_session_factory(engine),
            storage=storage,
            broker=broker,
            events=IngestionEvents(redis),
        )
        yield
        await broker.shutdown()
        await redis.aclose()
        await storage.close()
        await engine.dispose()

    app = FastAPI(
        title="Document chat API",
        lifespan=lifespan,
        max_body_size=settings.max_upload_bytes + MULTIPART_OVERHEAD_BYTES,
    )
    app.include_router(health.router)
    app.include_router(documents.router)
    return app
