import asyncio
from collections.abc import AsyncIterator
from dataclasses import replace
from io import BytesIO
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from docchat_api import conversations, documents
from docchat_api.ai import AiClient, AiUnavailableError
from docchat_api.limits import PERIOD, LimitReachedError
from docchat_api.resources import Resources
from docchat_api.settings import ApiSettings
from docchat_core.conversations import TokenUsage
from docchat_core.database import SessionFactory
from docchat_core.documents import Document, DocumentStatus, MediaType
from docchat_core.settings import CoreSettings
from docchat_core.storage import FileStorage
from sqlalchemy import func, select
from taskiq import InMemoryBroker
from taskiq.message import BrokerMessage


class SilentBroker(InMemoryBroker):
    async def kick(self, message: BrokerMessage) -> None:
        pass


class StartedRuns:
    async def start_run(self, message_id: UUID) -> None:
        pass


@pytest.fixture
async def resources(
    settings: CoreSettings, sessions: SessionFactory, storage: FileStorage
) -> AsyncIterator[Resources]:
    yield Resources(
        settings=ApiSettings(
            **settings.model_dump(),
            ai_url="http://127.0.0.1:9",
            daily_questions_per_user=2,
            daily_tokens_per_user=1000,
            max_documents_per_user=3,
            max_active_documents_per_user=2,
        ),
        sessions=sessions,
        storage=storage,
        broker=cast(Any, SilentBroker()),
        events=cast(Any, None),
        index=cast(Any, None),
        answers=cast(Any, None),
        verifier=cast(Any, None),
        ai=cast(Any, StartedRuns()),
    )


async def upload(resources: Resources, owner: str) -> Document:
    return await documents.create_document(
        resources,
        owner_id=owner,
        filename="a.pdf",
        media_type=MediaType.PDF,
        size_bytes=4,
        body=BytesIO(b"%PDF"),
    )


async def documents_of(resources: Resources, owner: str) -> int:
    async with resources.sessions() as session:
        count = await session.scalar(
            select(func.count()).select_from(Document).where(Document.owner_id == owner)
        )
    return count or 0


async def test_simultaneous_uploads_cannot_pass_the_limit_together(resources: Resources) -> None:
    owner = uuid4().hex
    results = await asyncio.gather(
        *(upload(resources, owner) for _ in range(6)), return_exceptions=True
    )
    refused = [item for item in results if isinstance(item, LimitReachedError)]
    assert len(refused) == 4
    assert {item.code for item in refused} == {"too_many_in_progress"}
    assert await documents_of(resources, owner) == 2


async def test_the_number_of_documents_is_limited(resources: Resources) -> None:
    owner = uuid4().hex
    for _ in range(3):
        document = await upload(resources, owner)
        async with resources.sessions.begin() as session:
            stored = await session.get(Document, document.id)
            assert stored
            stored.status = DocumentStatus.COMPLETED
    with pytest.raises(LimitReachedError) as refused:
        await upload(resources, owner)
    assert refused.value.code == "document_limit_reached"
    assert refused.value.resets_at is None


async def usage_rows(resources: Resources, owner: str) -> int:
    async with resources.sessions() as session:
        count = await session.scalar(
            select(func.count()).select_from(TokenUsage).where(TokenUsage.owner_id == owner)
        )
    return count or 0


async def test_simultaneous_questions_cannot_pass_the_limit_together(resources: Resources) -> None:
    owner = uuid4().hex
    asked = [await conversations.create_conversation(resources, owner_id=owner) for _ in range(3)]
    results = await asyncio.gather(
        *(conversations.ask(resources, item, "Why?", "unused") for item in asked),
        return_exceptions=True,
    )
    refused = [item for item in results if isinstance(item, LimitReachedError)]
    assert [item.code for item in refused] == ["daily_question_limit_reached"]
    assert refused[0].resets_at is not None
    assert await usage_rows(resources, owner) == 2


async def test_a_question_that_never_started_is_not_counted(resources: Resources) -> None:
    owner = uuid4().hex
    ai = AiClient("http://127.0.0.1:9", timeout_seconds=1)
    unavailable = replace(resources, ai=ai)
    conversation = await conversations.create_conversation(unavailable, owner_id=owner)
    with pytest.raises(AiUnavailableError):
        await conversations.ask(unavailable, conversation, "Why?", "unused")
    await ai.close()
    assert await usage_rows(resources, owner) == 0


async def test_the_token_limit_says_when_it_frees_up(resources: Resources) -> None:
    owner = uuid4().hex
    conversation = await conversations.create_conversation(resources, owner_id=owner)
    async with resources.sessions.begin() as session:
        session.add_all(
            [
                TokenUsage(message_id=uuid4(), owner_id=owner, tokens=1200),
            ]
        )
    with pytest.raises(LimitReachedError) as refused:
        await conversations.ask(resources, conversation, "Why?", "unused")
    async with resources.sessions() as session:
        first = await session.scalar(
            select(func.min(TokenUsage.created_at)).where(TokenUsage.owner_id == owner)
        )
    assert refused.value.code == "daily_token_limit_reached"
    assert first is not None
    assert refused.value.resets_at == first + PERIOD
