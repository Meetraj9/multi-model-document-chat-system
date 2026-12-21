import logging
from typing import Annotated

from docchat_core.embedding import EmbeddingError
from docchat_core.index import SearchIndexError
from docchat_core.search import search_passages
from fastapi import APIRouter, Body, status

from docchat_api.dependencies import CurrentUser, ResourcesDep
from docchat_api.errors import api_error
from docchat_api.schemas import ErrorResponse, SearchRequest, SearchResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/search", tags=["search"])


@router.post(
    "",
    responses={
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
async def search(
    body: Annotated[SearchRequest, Body()], user_id: CurrentUser, resources: ResourcesDep
) -> SearchResponse:
    try:
        passages = await search_passages(
            resources.sessions,
            resources.index,
            user_id=user_id,
            query=body.query,
            document_ids=body.document_ids,
            kinds=body.kinds,
            limit=body.limit,
        )
    except (EmbeddingError, SearchIndexError) as error:
        logger.exception("Search failed")
        raise api_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "search_unavailable",
            "Search is not available right now. Try again shortly.",
        ) from error
    return SearchResponse(passages=passages)
