import asyncio
import contextlib
import logging
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import AbstractContextManager
from typing import Annotated
from uuid import UUID

from docchat_core.database import create_engine, create_session_factory
from docchat_core.embedding import EmbeddingClient
from docchat_core.events import IngestionEvents
from docchat_core.index import ChunkIndex
from docchat_core.model_limits import SharedRateLimiter
from docchat_core.queue import TaskName, create_broker
from docchat_core.storage import FileStorage
from docchat_core.tracing import configure_tracing, trace
from langchain_openai import ChatOpenAI
from redis.asyncio import Redis
from taskiq import Context, TaskiqDepends, TaskiqEvents, TaskiqState

from docchat_worker.details import DetailsReader
from docchat_worker.indexing import DocumentIndexer
from docchat_worker.ingestion import Ingestion
from docchat_worker.parsing import PageParser
from docchat_worker.reuse import PageReuse
from docchat_worker.settings import WorkerSettings
from docchat_worker.vision import VisionReader

logger = logging.getLogger(__name__)

settings = WorkerSettings()
broker = create_broker(settings)


async def _maintain(ingestion: Ingestion) -> None:
    next_orphan_check = time.monotonic()
    while True:
        try:
            await ingestion.release_stale_work()
            if time.monotonic() >= next_orphan_check:
                if deleted := await ingestion.delete_orphaned_files():
                    logger.warning("Deleted files of %d documents without a record", deleted)
                next_orphan_check = (
                    time.monotonic() + settings.orphan_check_interval.total_seconds()
                )
        except Exception:
            logger.exception("Maintenance failed; it will run again")
        await asyncio.sleep(settings.sweep_interval.total_seconds())


def _model(redis: Redis) -> tuple[ChatOpenAI, SharedRateLimiter] | None:
    if settings.openai_api_key is None:
        logger.warning("No model key is set, so details and requested regions are not read")
        return None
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
        reasoning_effort=settings.model_reasoning_effort,
        rate_limiter=limiter,
        use_responses_api=True,
        store=False,
    )
    return model, limiter


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def startup(state: TaskiqState) -> None:
    await asyncio.to_thread(configure_tracing, settings)
    state.engine = create_engine(settings.database_url)
    state.redis = Redis.from_url(str(settings.redis_url))
    state.storage = FileStorage(settings.storage_url, settings.storage_timeout_seconds)
    state.embedder = EmbeddingClient(settings.embedding_url, settings.embedding_timeout_seconds)
    state.index = ChunkIndex.connect(settings, state.embedder)
    # PDFium is not thread-safe, so all file work runs on a single thread.
    state.executor = ThreadPoolExecutor(max_workers=1)
    sessions = create_session_factory(state.engine)
    model = _model(state.redis)
    state.ingestion = Ingestion(
        settings=settings,
        sessions=sessions,
        storage=state.storage,
        events=IngestionEvents(state.redis),
        broker=broker,
        parser=PageParser(settings),
        executor=state.executor,
        reuse=PageReuse(sessions, state.storage),
        indexer=DocumentIndexer(settings, sessions, state.storage, state.embedder, state.index),
        index=state.index,
        vision=VisionReader(*model, settings) if model else None,
        details=DetailsReader(*model, settings) if model else None,
    )
    await asyncio.get_running_loop().run_in_executor(
        state.executor, state.ingestion.parser.load_models
    )
    state.maintenance = asyncio.create_task(_maintain(state.ingestion))


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def shutdown(state: TaskiqState) -> None:
    state.maintenance.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await state.maintenance
    state.executor.shutdown()
    await state.storage.close()
    await state.index.close()
    await state.embedder.close()
    await state.redis.aclose()
    await state.engine.dispose()


def _traced(
    task: TaskName, document_id: UUID, context: Context, **inputs: object
) -> AbstractContextManager[object]:
    """All jobs of one document share a session."""
    return trace(
        task,
        request_id=context.message.task_id,
        session_id=str(document_id),
        inputs={"document_id": str(document_id), **inputs},
    )


@broker.task(task_name=TaskName.PROCESS_DOCUMENT)
async def process_document(document_id: UUID, context: Annotated[Context, TaskiqDepends()]) -> None:
    with _traced(TaskName.PROCESS_DOCUMENT, document_id, context):
        await context.state.ingestion.process_document(document_id)


@broker.task(task_name=TaskName.PARSE_PAGES)
async def parse_pages(
    document_id: UUID, numbers: list[int], context: Annotated[Context, TaskiqDepends()]
) -> None:
    with _traced(TaskName.PARSE_PAGES, document_id, context, numbers=numbers):
        await context.state.ingestion.parse_pages(document_id, numbers)


@broker.task(task_name=TaskName.BUILD_TABLES)
async def build_tables(document_id: UUID, context: Annotated[Context, TaskiqDepends()]) -> None:
    with _traced(TaskName.BUILD_TABLES, document_id, context):
        await context.state.ingestion.build_tables(document_id)


@broker.task(task_name=TaskName.INDEX_DOCUMENT)
async def index_document(document_id: UUID, context: Annotated[Context, TaskiqDepends()]) -> None:
    with _traced(TaskName.INDEX_DOCUMENT, document_id, context):
        await context.state.ingestion.index_document(document_id)


@broker.task(task_name=TaskName.READ_REGIONS)
async def read_regions(document_id: UUID, context: Annotated[Context, TaskiqDepends()]) -> None:
    with _traced(TaskName.READ_REGIONS, document_id, context):
        await context.state.ingestion.read_regions(document_id)
