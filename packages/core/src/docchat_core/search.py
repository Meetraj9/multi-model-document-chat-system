from collections.abc import Sequence
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import select

from docchat_core.chunks import Chunk, ChunkKind
from docchat_core.content import Region
from docchat_core.database import SessionFactory
from docchat_core.documents import Document
from docchat_core.index import ChunkIndex


class FoundPassage(BaseModel):
    chunk_id: UUID
    document_id: UUID
    filename: str
    page: int
    kind: ChunkKind
    heading_path: list[str]
    text: str
    regions: list[Region]
    table_id: UUID | None
    score: float


async def search_passages(
    sessions: SessionFactory,
    index: ChunkIndex,
    *,
    user_id: str,
    query: str,
    document_ids: Sequence[UUID] | None = None,
    kinds: Sequence[ChunkKind] | None = None,
    limit: int,
) -> list[FoundPassage]:
    scored = await index.search(
        user_id=user_id, query=query, document_ids=document_ids, kinds=kinds, limit=limit
    )
    async with sessions() as session:
        # Ownership is checked again here, so a mistake in the index cannot expose a passage.
        rows = await session.execute(
            select(Chunk, Document.filename)
            .join(Document, Document.id == Chunk.document_id)
            .where(Chunk.id.in_([hit.id for hit in scored]), Document.owner_id == user_id)
        )
        found = {chunk.id: (chunk, filename) for chunk, filename in rows}
    return [
        FoundPassage(
            chunk_id=chunk.id,
            document_id=chunk.document_id,
            filename=filename,
            page=chunk.page,
            kind=chunk.kind,
            heading_path=chunk.heading_path,
            text=chunk.text,
            regions=[Region.model_validate(region) for region in chunk.regions],
            table_id=chunk.table_id,
            score=hit.score,
        )
        for hit in scored
        if hit.id in found
        for chunk, filename in [found[hit.id]]
    ]
