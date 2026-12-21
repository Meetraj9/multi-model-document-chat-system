from enum import StrEnum
from uuid import UUID

from taskiq import AsyncBroker
from taskiq.kicker import AsyncKicker
from taskiq_redis import RedisStreamBroker

from docchat_core.settings import CoreSettings


class TaskName(StrEnum):
    INSPECT_DOCUMENT = "documents.inspect"


def create_broker(settings: CoreSettings) -> RedisStreamBroker:
    return RedisStreamBroker(
        url=str(settings.redis_url),
        # Start from the oldest message: the default skips jobs queued before the first worker runs.
        consumer_id="0",
        # Fetch one job at a time so a busy worker does not hold jobs an idle one could take.
        xread_count=1,
        maxlen=settings.queue_max_length,
    )


async def enqueue_document_task(broker: AsyncBroker, task: TaskName, document_id: UUID) -> None:
    kicker: AsyncKicker[..., None] = AsyncKicker(task_name=task, broker=broker, labels={})
    await kicker.kiq(document_id=str(document_id))
