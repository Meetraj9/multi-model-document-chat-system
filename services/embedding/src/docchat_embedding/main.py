import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Annotated

from docchat_core.embedding import (
    EmbeddingsResponse,
    ModelInfo,
    TextsRequest,
    TokenCountsResponse,
)
from fastapi import Depends, FastAPI, HTTPException, Request, status

from docchat_embedding.model import EmbeddingModel, TextTooLongError
from docchat_embedding.settings import EmbeddingSettings


def get_model(request: Request) -> EmbeddingModel:
    model: EmbeddingModel = request.app.state.model
    return model


ModelDep = Annotated[EmbeddingModel, Depends(get_model)]


def create_app(settings: EmbeddingSettings | None = None) -> FastAPI:
    settings = settings or EmbeddingSettings()
    # A question is embedded beside a batch of passages instead of waiting behind it.
    slots = asyncio.Semaphore(settings.max_concurrent_requests)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.model = await asyncio.to_thread(EmbeddingModel, settings)
        yield

    app = FastAPI(title="Embedding service", lifespan=lifespan)

    @app.get("/model")
    async def model_info(model: ModelDep) -> ModelInfo:
        return ModelInfo(model=model.name, dimensions=settings.dimensions)

    @app.post("/embeddings")
    async def embeddings(body: TextsRequest, model: ModelDep) -> EmbeddingsResponse:
        try:
            async with slots:
                vectors = await asyncio.to_thread(model.embed, body.texts)
        except TextTooLongError as error:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
        return EmbeddingsResponse(model=model.name, dimensions=settings.dimensions, vectors=vectors)

    @app.post("/token-counts")
    async def token_counts(body: TextsRequest, model: ModelDep) -> TokenCountsResponse:
        return TokenCountsResponse(counts=await asyncio.to_thread(model.count_tokens, body.texts))

    return app
