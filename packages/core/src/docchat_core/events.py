import logging
from collections.abc import AsyncIterator, Mapping
from enum import StrEnum
from typing import cast
from uuid import UUID

from pydantic import BaseModel
from redis.asyncio import Redis
from redis.exceptions import RedisError

from docchat_core.conversations import Chart, Citation, MessageStatus, Usage
from docchat_core.documents import DocumentStatus, PageMethod, PageStatus

logger = logging.getLogger(__name__)

EVENT_TTL_SECONDS = 24 * 60 * 60
MAX_EVENTS_PER_STREAM = 5_000
FIRST_EVENT_ID = "0-0"


class DocumentEvent(BaseModel):
    status: DocumentStatus
    page_count: int | None = None
    error_code: str | None = None


class PageEvent(BaseModel):
    number: int
    status: PageStatus
    method: PageMethod | None = None
    error_code: str | None = None


class AnswerStage(StrEnum):
    THINKING = "thinking"
    SEARCHING = "searching"
    READING = "reading"
    CALCULATING = "calculating"
    CHECKING = "checking"


class StatusEvent(BaseModel):
    stage: AnswerStage
    detail: str | None = None


class ClaimEvent(BaseModel):
    position: int
    text: str
    citations: list[Citation]


class ChartEvent(BaseModel):
    """Follows the claims whose query result it draws."""

    chart: Chart


class RefusalEvent(BaseModel):
    """What the documents do not say. It follows the claims if part of the question is answered."""

    reason: str


class DoneEvent(BaseModel):
    outcome: MessageStatus
    removed_claims: int
    usage: Usage


class ErrorEvent(BaseModel):
    code: str
    message: str


type _Entry = tuple[bytes, dict[bytes, bytes]]
type IngestionEvent = DocumentEvent | PageEvent
type AnswerEvent = StatusEvent | ClaimEvent | ChartEvent | RefusalEvent | DoneEvent | ErrorEvent


class EventLog[E: BaseModel]:
    """Progress that a client can follow live, and again from the last event it received."""

    def __init__(self, redis: Redis, prefix: str, types: Mapping[str, type[E]]) -> None:
        self._redis = redis
        self._prefix = prefix
        self._types = types
        self._names = {event_type: name for name, event_type in types.items()}

    def name(self, event: E) -> str:
        return self._names[type(event)]

    async def publish(self, subject: UUID, event: E) -> None:
        key = self._key(subject)
        try:
            async with self._redis.pipeline(transaction=False) as pipeline:
                pipeline.xadd(
                    key,
                    {"name": self.name(event), "data": event.model_dump_json()},
                    maxlen=MAX_EVENTS_PER_STREAM,
                )
                pipeline.expire(key, EVENT_TTL_SECONDS)
                await pipeline.execute()
        except RedisError:
            # Progress is a convenience: Postgres holds the real state.
            logger.warning("Could not publish progress for %s", subject, exc_info=True)

    async def latest_id(self, subject: UUID) -> str:
        entries = cast(list[_Entry], await self._redis.xrevrange(self._key(subject), count=1))
        return entries[0][0].decode() if entries else FIRST_EVENT_ID

    async def read(
        self, subject: UUID, after_id: str, block_ms: int | None
    ) -> AsyncIterator[tuple[str, E]]:
        streams = cast(
            list[tuple[bytes, list[_Entry]]],
            await self._redis.xread({self._key(subject): after_id}, block=block_ms),
        )
        for _, entries in streams or []:
            for entry_id, fields in entries:
                event_type = self._types[fields[b"name"].decode()]
                yield entry_id.decode(), event_type.model_validate_json(fields[b"data"])

    def _key(self, subject: UUID) -> str:
        return f"{self._prefix}:{subject}"


INGESTION_EVENTS: Mapping[str, type[IngestionEvent]] = {
    "document": DocumentEvent,
    "page": PageEvent,
}
ANSWER_EVENTS: Mapping[str, type[AnswerEvent]] = {
    "status": StatusEvent,
    "claim": ClaimEvent,
    "chart": ChartEvent,
    "refusal": RefusalEvent,
    "done": DoneEvent,
    "error": ErrorEvent,
}


class IngestionEvents(EventLog[IngestionEvent]):
    def __init__(self, redis: Redis) -> None:
        super().__init__(redis, "events:documents", INGESTION_EVENTS)


class AnswerEvents(EventLog[AnswerEvent]):
    def __init__(self, redis: Redis) -> None:
        super().__init__(redis, "events:messages", ANSWER_EVENTS)
