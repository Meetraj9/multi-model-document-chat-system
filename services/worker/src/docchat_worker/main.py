import asyncio
import contextlib
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated
from uuid import UUID

from docchat_core.database import create_engine, create_session_factory
from docchat_core.queue import TaskName, create_broker, enqueue_document_task
from docchat_core.storage import FileStorage
from taskiq import Context, TaskiqDepends, TaskiqEvents, TaskiqState

from docchat_worker import documents
from docchat_worker.settings import WorkerSettings

logger = logging.getLogger(__name__)

settings = WorkerSettings()
broker = create_broker(settings)


async def _sweep(state: TaskiqState) -> None:
    while True:
        try:
            released = await documents.release_stale_documents(
                state.sessions,
                stale_after=settings.stale_after,
                max_attempts=settings.max_attempts,
            )
            for document_id in released:
                logger.warning("Requeueing stale document %s", document_id)
                await enqueue_document_task(broker, TaskName.INSPECT_DOCUMENT, document_id)
        except Exception:
            logger.exception("Sweep failed; it will run again")
        await asyncio.sleep(settings.sweep_interval.total_seconds())


@broker.on_event(TaskiqEvents.WORKER_STARTUP)
async def startup(state: TaskiqState) -> None:
    state.engine = create_engine(settings.database_url)
    state.sessions = create_session_factory(state.engine)
    state.storage = FileStorage(settings.storage_url, settings.storage_timeout_seconds)
    # PDFium is not thread-safe, so file inspection runs on a single thread.
    state.executor = ThreadPoolExecutor(max_workers=1)
    state.sweeper = asyncio.create_task(_sweep(state))


@broker.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def shutdown(state: TaskiqState) -> None:
    state.sweeper.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await state.sweeper
    state.executor.shutdown()
    await state.storage.close()
    await state.engine.dispose()


@broker.task(task_name=TaskName.INSPECT_DOCUMENT)
async def inspect_document(document_id: UUID, context: Annotated[Context, TaskiqDepends()]) -> None:
    state = context.state
    await documents.inspect_document(state.sessions, state.storage, state.executor, document_id)
