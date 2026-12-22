import logging
from typing import Annotated
from uuid import UUID

from docchat_core.auth import AuthUnavailableError, Identity, InvalidTokenError
from docchat_core.documents import Document
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from docchat_api import documents
from docchat_api.errors import api_error
from docchat_api.resources import Resources

logger = logging.getLogger(__name__)


def get_resources(request: Request) -> Resources:
    resources: Resources = request.app.state.resources
    return resources


ResourcesDep = Annotated[Resources, Depends(get_resources)]


_bearer = HTTPBearer(auto_error=False, description="An access token from the identity provider.")


async def get_identity(
    resources: ResourcesDep,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> Identity:
    if credentials is None:
        raise _unauthenticated("Sign-in is required.", 'Bearer realm="docchat"')
    try:
        identity = await resources.verifier.verify(credentials.credentials)
    except InvalidTokenError as error:
        raise _unauthenticated(str(error), 'Bearer error="invalid_token"') from error
    except AuthUnavailableError as error:
        logger.exception("Could not check a token")
        raise api_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "sign_in_unavailable",
            "Sign-in cannot be checked right now. Try again shortly.",
        ) from error
    if resources.settings.auth_user_role not in identity.roles:
        raise api_error(
            status.HTTP_403_FORBIDDEN, "forbidden", "This account may not use documents."
        )
    return identity


CurrentIdentity = Annotated[Identity, Depends(get_identity)]


def get_current_user(identity: CurrentIdentity) -> str:
    return identity.subject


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


def _unauthenticated(message: str, challenge: str) -> HTTPException:
    return api_error(
        status.HTTP_401_UNAUTHORIZED,
        "unauthenticated",
        message,
        headers={"WWW-Authenticate": challenge},
    )
