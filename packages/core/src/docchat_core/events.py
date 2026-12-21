import logging
from collections.abc import AsyncIterator
from typing import cast
from uuid import UUID

from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from docchat_core.documents import DocumentStatus, PageMethod, PageStatus

logger = logging.getLogger(__name__)

EVENT_TTL_SECONDS = 24 * 60 * 60
MAX_EVENTS_PER_DOCUMENT = 5_000


class DocumentEvent(BaseModel):
    status: DocumentStatus
    page_count: int | None = None
    error_code: str | None = None


class PageEvent(BaseModel):
    number: int
    status: PageStatus
    method: PageMethod | None = None
    error_code: str | None = None


type _Entry = tuple[bytes, dict[bytes, bytes]]
type IngestionEvent = DocumentEvent | PageEvent

_EVENT_TYPES: dict[str, type[DocumentEvent] | type[PageEvent]] = {
    "document": DocumentEvent,
    "page": PageEvent,
}


def event_name(event: IngestionEvent) -> str:
    return "document" if isinstance(event, DocumentEvent) else "page"


def _stream_key(document_id: UUID) -> str:
    return f"events:documents:{document_id}"


class IngestionEvents:
    def __init__(self, redis: Redis) -> None:
        self._redis = redis

    async def publish(self, document_id: UUID, event: IngestionEvent) -> None:
        key = _stream_key(document_id)
        try:
            async with self._redis.pipeline(transaction=False) as pipeline:
                pipeline.xadd(
                    key,
                    {"name": event_name(event), "data": event.model_dump_json()},
                    maxlen=MAX_EVENTS_PER_DOCUMENT,
                )
                pipeline.expire(key, EVENT_TTL_SECONDS)
                await pipeline.execute()
        except RedisError:
            # Progress is a convenience: Postgres holds the real state.
            logger.warning("Could not publish progress for %s", document_id, exc_info=True)

    async def latest_id(self, document_id: UUID) -> str:
        entries = cast(list[_Entry], await self._redis.xrevrange(_stream_key(document_id), count=1))
        return entries[0][0].decode() if entries else "0-0"

    async def read(
        self, document_id: UUID, after_id: str, block_ms: int
    ) -> AsyncIterator[tuple[str, IngestionEvent]]:
        key = _stream_key(document_id)
        streams = cast(
            list[tuple[bytes, list[_Entry]]],
            await self._redis.xread({key: after_id}, block=block_ms),
        )
        for _, entries in streams or []:
            for entry_id, fields in entries:
                event_type = _EVENT_TYPES[fields[b"name"].decode()]
                yield entry_id.decode(), event_type.model_validate_json(fields[b"data"])
