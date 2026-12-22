import asyncio
import hashlib
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Self, cast
from uuid import UUID

from pydantic import BaseModel
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.exceptions import ApiException, UnexpectedResponse
from qdrant_client.models import (
    Condition,
    Distance,
    Document,
    FieldCondition,
    Filter,
    FilterSelector,
    HasIdCondition,
    HnswConfigDiff,
    IdfCorpusParams,
    KeywordIndexParams,
    KeywordIndexType,
    MatchAny,
    MatchValue,
    Modifier,
    PayloadSchemaType,
    PointStruct,
    Prefetch,
    Rrf,
    RrfQuery,
    SearchParams,
    SparseVectorParams,
    VectorParams,
)

from docchat_core.chunks import ChunkKind
from docchat_core.embedding import EmbeddingClient, ModelInfo
from docchat_core.http import CONNECTION_LIMITS
from docchat_core.settings import CoreSettings

_COLLECTION_PREFIX = "chunks-"
_MEANING = "meaning"
_KEYWORDS = "keywords"
# Runs inside Qdrant, so it needs no service of its own.
_KEYWORD_MODEL = "qdrant/bm25"
_CONFLICT = 409


class SearchIndexError(Exception):
    pass


class IndexedChunk(BaseModel):
    id: UUID
    user_id: str
    document_id: UUID
    page: int
    kind: ChunkKind
    content_key: str
    text: str
    # Indexed ahead of its document, so that its vector is ready; never found by a search.
    ready: bool = True


class ScoredChunk(BaseModel):
    id: UUID
    score: float


@asynccontextmanager
async def _reported() -> AsyncIterator[None]:
    try:
        yield
    except ApiException as error:
        raise SearchIndexError("The search index failed") from error


class ChunkIndex:
    """Passages of every user in Qdrant, in one collection per embedding model.

    The collection follows from the model that made a vector, so vectors of two models never mix.
    """

    def __init__(
        self,
        client: AsyncQdrantClient,
        embedder: EmbeddingClient,
        *,
        candidates: int,
        keyword_weight: float,
    ) -> None:
        self._client = client
        self._embedder = embedder
        self._candidates = candidates
        self._keyword_weight = keyword_weight
        self._ready: set[str] = set()

    @classmethod
    def connect(cls, settings: CoreSettings, embedder: EmbeddingClient) -> Self:
        client = AsyncQdrantClient(
            url=settings.qdrant_url,
            timeout=settings.qdrant_timeout_seconds,
            limits=CONNECTION_LIMITS,
        )
        return cls(
            client,
            embedder,
            candidates=settings.search_candidates,
            keyword_weight=settings.search_keyword_weight,
        )

    async def add(self, chunks: Sequence[IndexedChunk]) -> None:
        async with _reported():
            info = await self._embedder.model_info()
            collection = await self._collection(info)
            vectors = await self._stored_vectors(collection, {c.content_key for c in chunks})
            missing = {c.content_key: c.text for c in chunks if c.content_key not in vectors}
            if missing:
                response = await self._embedder.embed(list(missing.values()))
                if response.model != info.model:
                    raise SearchIndexError("The embedding model changed during indexing")
                vectors.update(zip(missing, response.vectors, strict=True))
            await self._client.upsert(
                collection,
                [
                    PointStruct(
                        id=str(chunk.id),
                        vector={
                            _MEANING: vectors[chunk.content_key],
                            _KEYWORDS: Document(text=chunk.text, model=_KEYWORD_MODEL),
                        },
                        payload=chunk.model_dump(mode="json", exclude={"id", "text"}),
                    )
                    for chunk in chunks
                ],
                wait=True,
            )

    async def keep_only(self, document_id: UUID, chunk_ids: Sequence[UUID]) -> None:
        """Removes what an earlier version of the document left behind."""
        async with _reported():
            collection = await self._collection(await self._embedder.model_info())
            await self._delete(
                collection,
                Filter(
                    must=[_matches("document_id", str(document_id))],
                    must_not=[HasIdCondition(has_id=[str(chunk_id) for chunk_id in chunk_ids])],
                ),
            )

    async def remove_not_ready(self, document_id: UUID) -> None:
        async with _reported():
            collection = await self._collection(await self._embedder.model_info())
            await self._delete(
                collection, Filter(must=[_matches("document_id", str(document_id)), _NOT_READY])
            )

    async def remove_document(self, document_id: UUID) -> None:
        async with _reported():
            for collection in await self._collections():
                await self._delete(
                    collection, Filter(must=[_matches("document_id", str(document_id))])
                )

    async def search(
        self,
        *,
        user_id: str,
        query: str,
        document_ids: Sequence[UUID] | None,
        kinds: Sequence[ChunkKind] | None,
        limit: int,
    ) -> list[ScoredChunk]:
        async with _reported():
            embedded = await self._embedder.embed([query])
            collection = await self._collection(embedded)
            owned = _matches("user_id", user_id)
            conditions: list[Condition] = [owned]
            if document_ids is not None:
                conditions.append(_matches("document_id", [str(value) for value in document_ids]))
            if kinds is not None:
                conditions.append(_matches("kind", list(kinds)))
            allowed = Filter(must=conditions, must_not=[_NOT_READY])
            candidates = max(self._candidates, limit)
            response = await self._client.query_points(
                collection,
                prefetch=[
                    Prefetch(
                        query=embedded.vectors[0],
                        using=_MEANING,
                        filter=allowed,
                        limit=candidates,
                    ),
                    Prefetch(
                        query=Document(text=query, model=_KEYWORD_MODEL),
                        using=_KEYWORDS,
                        filter=allowed,
                        # How rare a word is depends on this user's passages only.
                        params=SearchParams(
                            idf=IdfCorpusParams(corpus=Filter(must=[owned], must_not=[_NOT_READY]))
                        ),
                        limit=candidates,
                    ),
                ],
                query=RrfQuery(rrf=Rrf(weights=[1.0, self._keyword_weight])),
                limit=limit,
                with_payload=False,
            )
        return [ScoredChunk(id=UUID(str(p.id)), score=p.score) for p in response.points]

    async def _collection(self, info: ModelInfo) -> str:
        name = _COLLECTION_PREFIX + hashlib.sha256(info.model.encode()).hexdigest()[:16]
        if name in self._ready:
            return name
        if not await self._client.collection_exists(name):
            try:
                await self._client.create_collection(
                    name,
                    vectors_config={
                        _MEANING: VectorParams(
                            size=info.dimensions, distance=Distance.COSINE, on_disk=True
                        )
                    },
                    sparse_vectors_config={_KEYWORDS: SparseVectorParams(modifier=Modifier.IDF)},
                    # A graph per user instead of one over everybody's passages.
                    hnsw_config=HnswConfigDiff(m=0, payload_m=16),
                    metadata={"embedding_model": info.model},
                )
            except UnexpectedResponse as error:
                # Another process created it at the same moment.
                if error.status_code != _CONFLICT:
                    raise
        await self._client.create_payload_index(
            name, "user_id", KeywordIndexParams(type=KeywordIndexType.KEYWORD, is_tenant=True)
        )
        for field in ("document_id", "kind", "content_key"):
            await self._client.create_payload_index(name, field, PayloadSchemaType.KEYWORD)
        await self._client.create_payload_index(name, "ready", PayloadSchemaType.BOOL)
        self._ready.add(name)
        return name

    async def _collections(self) -> list[str]:
        response = await self._client.get_collections()
        names = [collection.name for collection in response.collections]
        return [name for name in names if name.startswith(_COLLECTION_PREFIX)]

    async def _stored_vectors(self, collection: str, keys: set[str]) -> dict[str, list[float]]:
        """Vectors made earlier from the same text, for any document of any user."""

        async def find(key: str) -> list[float] | None:
            records, _ = await self._client.scroll(
                collection,
                scroll_filter=Filter(must=[_matches("content_key", key)]),
                limit=1,
                with_payload=False,
                with_vectors=[_MEANING],
            )
            if not records:
                return None
            return cast(dict[str, list[float]], records[0].vector)[_MEANING]

        ordered = list(keys)
        found = await asyncio.gather(*(find(key) for key in ordered))
        return {key: vector for key, vector in zip(ordered, found, strict=True) if vector}

    async def _delete(self, collection: str, points: Filter) -> None:
        await self._client.delete(collection, FilterSelector(filter=points), wait=True)

    async def close(self) -> None:
        await self._client.close()


_NOT_READY = FieldCondition(key="ready", match=MatchValue(value=False))


def _matches(field: str, value: str | list[str]) -> FieldCondition:
    match = MatchValue(value=value) if isinstance(value, str) else MatchAny(any=value)
    return FieldCondition(key=field, match=match)
