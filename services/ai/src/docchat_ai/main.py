import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from uuid import UUID

import mlflow
from docchat_core.database import create_engine, create_session_factory
from docchat_core.embedding import EmbeddingClient
from docchat_core.events import AnswerEvents
from docchat_core.index import ChunkIndex
from docchat_core.model_limits import SharedRateLimiter
from docchat_core.storage import FileStorage
from docchat_core.tracing import configure_tracing
from fastapi import FastAPI, HTTPException, Request, status
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from redis.asyncio import Redis

from docchat_ai.agent import build_conversation
from docchat_ai.checkpoints import delete_orphans, open_checkpointer
from docchat_ai.library import Library
from docchat_ai.runs import Runs
from docchat_ai.settings import AiSettings

logger = logging.getLogger(__name__)


async def _maintain(runs: Runs, checkpointer: AsyncPostgresSaver, settings: AiSettings) -> None:
    while True:
        try:
            await runs.fail_stale()
            await delete_orphans(runs.sessions, checkpointer)
        except Exception:
            logger.exception("Maintenance failed; it will run again")
        await asyncio.sleep(settings.stale_run_after.total_seconds() / 2)


def create_app(settings: AiSettings | None = None) -> FastAPI:
    settings = settings or AiSettings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if await asyncio.to_thread(configure_tracing, settings):
            mlflow.langchain.autolog()
        engine = create_engine(settings.database_url)
        sessions = create_session_factory(engine)
        redis = Redis.from_url(str(settings.redis_url))
        storage = FileStorage(settings.storage_url, settings.storage_timeout_seconds)
        embedder = EmbeddingClient(settings.embedding_url, settings.embedding_timeout_seconds)
        index = ChunkIndex.connect(settings, embedder)
        limiter = SharedRateLimiter(
            redis,
            name=settings.model_name,
            requests=settings.model_requests_per_minute,
            tokens=settings.model_tokens_per_minute,
        )
        model = ChatOpenAI(
            model=settings.model_name,
            api_key=settings.openai_api_key,
            timeout=settings.model_timeout_seconds,
            max_retries=settings.model_max_retries,
            max_tokens=settings.max_output_tokens,
            reasoning_effort=settings.model_reasoning_effort,
            rate_limiter=limiter,
            # The only OpenAI interface that combines tools with reasoning.
            use_responses_api=True,
            # Nothing is kept by the provider, so the reasoning has to travel with the messages.
            store=False,
            include=["reasoning.encrypted_content"],
        )
        async with open_checkpointer(settings) as checkpointer:
            runs = Runs(
                settings=settings,
                sessions=sessions,
                library=Library(sessions, storage, index),
                events=AnswerEvents(redis),
                limiter=limiter,
                conversation=build_conversation(
                    model,
                    model.model_copy(update={"reasoning_effort": settings.guard_reasoning_effort}),
                    settings,
                    checkpointer,
                ),
                checkpointer=checkpointer,
            )
            app.state.runs = runs
            maintenance = asyncio.create_task(_maintain(runs, checkpointer, settings))
            yield
            maintenance.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await maintenance
            await runs.stop()
        await redis.aclose()
        await storage.close()
        await index.close()
        await embedder.close()
        await engine.dispose()

    app = FastAPI(title="AI service", lifespan=lifespan)

    @app.get("/health/live")
    async def live() -> dict[str, bool]:
        return {"live": True}

    @app.post("/runs/{message_id}", status_code=status.HTTP_202_ACCEPTED)
    async def start_run(message_id: UUID, request: Request) -> None:
        runs: Runs = request.app.state.runs
        if not await runs.start(message_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "No such question is waiting.")

    return app
