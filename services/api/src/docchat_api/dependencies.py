from typing import Annotated
from uuid import UUID

from docchat_core.documents import Document
from fastapi import Depends, Header, Request, status

from docchat_api import documents
from docchat_api.errors import api_error
from docchat_api.resources import Resources


def get_resources(request: Request) -> Resources:
    resources: Resources = request.app.state.resources
    return resources


ResourcesDep = Annotated[Resources, Depends(get_resources)]


def get_current_user(
    resources: ResourcesDep,
    x_user_id: Annotated[str | None, Header(min_length=1, max_length=255)] = None,
) -> str:
    if not resources.settings.dev_auth_enabled or x_user_id is None:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "unauthenticated", "Sign-in is required.")
    return x_user_id


CurrentUser = Annotated[str, Depends(get_current_user)]


async def get_owned_document(
    document_id: UUID, user_id: CurrentUser, resources: ResourcesDep
) -> Document:
    document = await documents.get_document(resources, owner_id=user_id, document_id=document_id)
    if document is None:
        raise api_error(
            status.HTTP_404_NOT_FOUND, "document_not_found", "The document was not found."
        )
    return document


OwnedDocument = Annotated[Document, Depends(get_owned_document)]
