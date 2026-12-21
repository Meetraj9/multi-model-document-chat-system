import asyncio
import random
from typing import cast
from uuid import UUID, uuid4

import pytest
from docchat_core.chunks import Chunk, ChunkKind, content_key
from docchat_core.database import SessionFactory
from docchat_core.documents import Document, DocumentStatus, MediaType
from docchat_core.embedding import EmbeddingClient, EmbeddingsResponse
from docchat_core.index import ChunkIndex, IndexedChunk
from docchat_core.search import FoundPassage, search_passages
from docchat_core.settings import CoreSettings
from sqlalchemy import select

from .stubs import DIMENSIONS, StubEmbedder

WORDS = ("pump", "valve", "motor", "level", "station", "report", "budget", "risk")


async def add(
    sessions: SessionFactory,
    index: ChunkIndex,
    owner: str,
    texts: list[str],
    kind: ChunkKind = ChunkKind.TEXT,
) -> UUID:
    document = Document(
        id=uuid4(),
        owner_id=owner,
        filename=f"{owner}.pdf",
        media_type=MediaType.PDF,
        size_bytes=1,
        sha256=uuid4().hex * 2,
        status=DocumentStatus.COMPLETED,
    )
    chunks = [
        Chunk(
            id=uuid4(),
            document_id=document.id,
            position=position,
            page=position + 1,
            kind=kind,
            heading_path=[],
            text=text,
            regions=[],
            content_key=content_key(text),
        )
        for position, text in enumerate(texts)
    ]
    async with sessions.begin() as session:
        session.add(document)
        await session.flush()
        session.add_all(chunks)
    await index.add(
        [
            IndexedChunk(
                id=chunk.id,
                user_id=owner,
                document_id=document.id,
                page=chunk.page,
                kind=chunk.kind,
                content_key=chunk.content_key,
                text=chunk.text,
            )
            for chunk in chunks
        ]
    )
    return document.id


async def find(
    sessions: SessionFactory,
    index: ChunkIndex,
    owner: str,
    query: str,
    document_ids: list[UUID] | None = None,
    kinds: list[ChunkKind] | None = None,
) -> list[FoundPassage]:
    return await search_passages(
        sessions,
        index,
        user_id=owner,
        query=query,
        document_ids=document_ids,
        kinds=kinds,
        limit=50,
    )


async def test_no_query_returns_another_users_content(
    sessions: SessionFactory, index: ChunkIndex
) -> None:
    rng = random.Random(1)  # noqa: S311
    owners = [f"user-{uuid4()}" for _ in range(5)]
    documents = {
        owner: await add(
            sessions, index, owner, [" ".join(rng.choices(WORDS, k=6)) for _ in range(40)]
        )
        for owner in owners
    }
    for owner in owners:
        for word in WORDS:
            passages = await find(sessions, index, owner, word)
            assert passages
            assert {passage.document_id for passage in passages} == {documents[owner]}
        passages = await find(sessions, index, owner, "pump", document_ids=list(documents.values()))
        assert {passage.document_id for passage in passages} == {documents[owner]}


async def test_a_filter_naming_someone_elses_document_finds_nothing(
    sessions: SessionFactory, index: ChunkIndex
) -> None:
    owner, other = f"user-{uuid4()}", f"user-{uuid4()}"
    await add(sessions, index, owner, ["pump level"])
    theirs = await add(sessions, index, other, ["pump level"])
    assert await find(sessions, index, owner, "pump", document_ids=[theirs]) == []


async def test_a_wrong_owner_in_the_index_exposes_nothing(
    sessions: SessionFactory, index: ChunkIndex
) -> None:
    victim, reader = f"user-{uuid4()}", f"user-{uuid4()}"
    document_id = await add(sessions, index, victim, ["pump level"])
    async with sessions() as session:
        chunk = await session.scalar(select(Chunk.id).where(Chunk.document_id == document_id))
    assert chunk is not None
    await index.add(
        [
            IndexedChunk(
                id=chunk,
                user_id=reader,
                document_id=document_id,
                page=1,
                kind=ChunkKind.TEXT,
                content_key="k",
                text="pump level",
            )
        ]
    )
    assert await find(sessions, index, reader, "pump") == []


async def test_a_user_without_documents_finds_nothing(
    sessions: SessionFactory, index: ChunkIndex
) -> None:
    assert await find(sessions, index, f"user-{uuid4()}", "pump") == []


async def test_passages_can_be_limited_to_a_document_and_a_kind(
    sessions: SessionFactory, index: ChunkIndex
) -> None:
    owner = f"user-{uuid4()}"
    first = await add(sessions, index, owner, ["pump level"])
    second = await add(sessions, index, owner, ["pump level"], ChunkKind.TABLE)
    assert {p.document_id for p in await find(sessions, index, owner, "pump")} == {first, second}
    (passage,) = await find(sessions, index, owner, "pump", document_ids=[second])
    assert passage.document_id == second
    (passage,) = await find(sessions, index, owner, "pump", kinds=[ChunkKind.TABLE])
    assert passage.document_id == second


async def test_vectors_of_two_models_are_kept_apart(
    sessions: SessionFactory, index: ChunkIndex, embedder: StubEmbedder
) -> None:
    owner = f"user-{uuid4()}"
    document_id = await add(sessions, index, owner, ["pump level"])
    old = embedder.model
    embedder.model = f"test-{uuid4().hex}"
    assert await find(sessions, index, owner, "pump") == []
    embedder.model = old
    assert len(await find(sessions, index, owner, "pump")) == 1

    embedder.model = f"test-{uuid4().hex}"
    await index.remove_document(document_id)
    embedder.model = old
    assert (
        await index.search(user_id=owner, query="pump", document_ids=None, kinds=None, limit=5)
        == []
    )


async def test_two_workers_can_create_the_collection_together(
    settings: CoreSettings, index: ChunkIndex, embedder: StubEmbedder, sessions: SessionFactory
) -> None:
    other = ChunkIndex.connect(settings, cast(EmbeddingClient, embedder))
    owner = f"user-{uuid4()}"
    await asyncio.gather(
        add(sessions, index, owner, ["pump"]), add(sessions, other, owner, ["pump valve"])
    )
    assert len(await find(sessions, index, owner, "pump")) == 2


async def test_an_exact_code_is_found_among_similar_passages(
    sessions: SessionFactory,
    index: ChunkIndex,
    embedder: StubEmbedder,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Every text gets the same vector, as if the model saw no difference between codes.
    async def embed(texts: list[str]) -> EmbeddingsResponse:
        vector = [1.0] + [0.0] * (DIMENSIONS - 1)
        return EmbeddingsResponse(
            model=embedder.model, dimensions=DIMENSIONS, vectors=[vector] * len(texts)
        )

    monkeypatch.setattr(embedder, "embed", embed)
    owner = f"user-{uuid4()}"
    await add(sessions, index, owner, [f"Replace part KX-{number}." for number in range(100, 180)])
    passages = await find(sessions, index, owner, "What is KX-157 for?")
    assert "Replace part KX-157." in [passage.text for passage in passages[:5]]
