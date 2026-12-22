from enum import StrEnum
from uuid import UUID

from taskiq import AsyncBroker
from taskiq.kicker import AsyncKicker
from taskiq_redis import RedisStreamBroker

from docchat_core.settings import CoreSettings


class TaskName(StrEnum):
    PROCESS_DOCUMENT = "documents.process"
    PARSE_PAGES = "documents.parse_pages"
    BUILD_TABLES = "documents.build_tables"
    INDEX_DOCUMENT = "documents.index"
    READ_REGIONS = "documents.read_regions"


def create_broker(settings: CoreSettings) -> RedisStreamBroker:
    return RedisStreamBroker(
        url=str(settings.redis_url),
        # Start from the oldest message: the default skips jobs queued before the first worker runs.
        consumer_id="0",
        # Fetch one job at a time so a busy worker does not hold jobs an idle one could take.
        xread_count=1,
        maxlen=settings.queue_max_length,
    )


async def _enqueue(broker: AsyncBroker, task: TaskName, **arguments: object) -> None:
    kicker: AsyncKicker[..., None] = AsyncKicker(task_name=task, broker=broker, labels={})
    await kicker.kiq(**arguments)


async def enqueue_document(broker: AsyncBroker, document_id: UUID) -> None:
    await _enqueue(broker, TaskName.PROCESS_DOCUMENT, document_id=str(document_id))


async def enqueue_pages(broker: AsyncBroker, document_id: UUID, numbers: list[int]) -> None:
    await _enqueue(broker, TaskName.PARSE_PAGES, document_id=str(document_id), numbers=numbers)


async def enqueue_tables(broker: AsyncBroker, document_id: UUID) -> None:
    await _enqueue(broker, TaskName.BUILD_TABLES, document_id=str(document_id))


async def enqueue_indexing(broker: AsyncBroker, document_id: UUID) -> None:
    await _enqueue(broker, TaskName.INDEX_DOCUMENT, document_id=str(document_id))


async def enqueue_regions(broker: AsyncBroker, document_id: UUID) -> None:
    await _enqueue(broker, TaskName.READ_REGIONS, document_id=str(document_id))
