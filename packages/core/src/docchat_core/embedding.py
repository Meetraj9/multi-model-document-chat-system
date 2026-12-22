import httpx
from pydantic import BaseModel, Field

from docchat_core.http import CONNECTION_LIMITS

MAX_TEXTS_PER_REQUEST = 256


class EmbeddingError(Exception):
    pass


class TextsRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=MAX_TEXTS_PER_REQUEST)


class ModelInfo(BaseModel):
    # Changes whenever the same text would get a different vector.
    model: str
    dimensions: int


class EmbeddingsResponse(ModelInfo):
    vectors: list[list[float]]


class TokenCountsResponse(BaseModel):
    counts: list[int]


class EmbeddingClient:
    def __init__(self, base_url: str, timeout_seconds: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url, timeout=timeout_seconds, limits=CONNECTION_LIMITS
        )

    async def model_info(self) -> ModelInfo:
        return await self._request("GET", "/model", ModelInfo)

    async def embed(self, texts: list[str]) -> EmbeddingsResponse:
        return await self._request("POST", "/embeddings", EmbeddingsResponse, texts)

    async def count_tokens(self, texts: list[str]) -> list[int]:
        counts: list[int] = []
        for start in range(0, len(texts), MAX_TEXTS_PER_REQUEST):
            batch = texts[start : start + MAX_TEXTS_PER_REQUEST]
            response = await self._request("POST", "/token-counts", TokenCountsResponse, batch)
            counts += response.counts
        return counts

    async def _request[T: BaseModel](
        self, method: str, path: str, response_type: type[T], texts: list[str] | None = None
    ) -> T:
        body = TextsRequest(texts=texts).model_dump() if texts else None
        try:
            response = await self._client.request(method, path, json=body)
            response.raise_for_status()
        except httpx.HTTPError as error:
            raise EmbeddingError(f"The embedding service failed on {path}") from error
        return response_type.model_validate_json(response.content)

    async def close(self) -> None:
        await self._client.aclose()
