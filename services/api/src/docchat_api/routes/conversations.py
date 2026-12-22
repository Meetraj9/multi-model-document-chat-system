import logging
import time
from collections.abc import AsyncIterator, Sequence
from typing import Annotated, Any
from uuid import UUID

from docchat_core.conversations import Chart, Claim, Conversation, Message
from fastapi import APIRouter, Depends, Header, Query, status
from fastapi.sse import EventSourceResponse, ServerSentEvent

from docchat_api import conversations
from docchat_api.ai import AiUnavailableError
from docchat_api.dependencies import CurrentIdentity, CurrentUser, ResourcesDep
from docchat_api.errors import api_error, limit_error
from docchat_api.limits import LimitReachedError
from docchat_api.schemas import (
    ConversationPage,
    ConversationResponse,
    ErrorResponse,
    MessageResponse,
    QuestionRequest,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/conversations",
    tags=["conversations"],
    responses={status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse}},
)

NOT_FOUND: dict[int | str, dict[str, Any]] = {status.HTTP_404_NOT_FOUND: {"model": ErrorResponse}}


async def get_owned_conversation(
    conversation_id: UUID, user_id: CurrentUser, resources: ResourcesDep
) -> Conversation:
    conversation = await conversations.get_conversation(
        resources, owner_id=user_id, conversation_id=conversation_id
    )
    if conversation is None:
        raise api_error(
            status.HTTP_404_NOT_FOUND, "conversation_not_found", "The conversation was not found."
        )
    return conversation


OwnedConversation = Annotated[Conversation, Depends(get_owned_conversation)]


async def get_owned_message(
    message_id: UUID, conversation: OwnedConversation, resources: ResourcesDep
) -> Message:
    message = await conversations.get_message(resources, conversation.id, message_id)
    if message is None:
        raise api_error(
            status.HTTP_404_NOT_FOUND, "message_not_found", "The question was not found."
        )
    return message


OwnedMessage = Annotated[Message, Depends(get_owned_message)]


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_conversation(
    user_id: CurrentUser, resources: ResourcesDep
) -> ConversationResponse:
    conversation = await conversations.create_conversation(resources, owner_id=user_id)
    return ConversationResponse.model_validate(conversation)


@router.get("")
async def list_conversations(
    user_id: CurrentUser,
    resources: ResourcesDep,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ConversationPage:
    items, total = await conversations.list_conversations(
        resources, owner_id=user_id, limit=limit, offset=offset
    )
    return ConversationPage(
        items=[ConversationResponse.model_validate(item) for item in items], total=total
    )


@router.get("/{conversation_id}", responses=NOT_FOUND)
async def get_conversation(conversation: OwnedConversation) -> ConversationResponse:
    return ConversationResponse.model_validate(conversation)


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT, responses=NOT_FOUND)
async def delete_conversation(conversation: OwnedConversation, resources: ResourcesDep) -> None:
    await conversations.delete_conversation(resources, conversation.id)


@router.post(
    "/{conversation_id}/messages",
    status_code=status.HTTP_202_ACCEPTED,
    responses={
        **NOT_FOUND,
        status.HTTP_401_UNAUTHORIZED: {"model": ErrorResponse},
        status.HTTP_409_CONFLICT: {"model": ErrorResponse},
        status.HTTP_429_TOO_MANY_REQUESTS: {"model": ErrorResponse},
        status.HTTP_503_SERVICE_UNAVAILABLE: {"model": ErrorResponse},
    },
)
async def ask(
    body: QuestionRequest,
    conversation: OwnedConversation,
    identity: CurrentIdentity,
    resources: ResourcesDep,
) -> MessageResponse:
    """Starts answering a question. Follow the answer with the message's events."""
    if identity.expires_at - time.time() < resources.settings.question_token_seconds:
        raise api_error(
            status.HTTP_401_UNAUTHORIZED,
            "sign_in_expiring",
            "Your sign-in expires before the answer would finish. Refresh it and ask again.",
            headers={"WWW-Authenticate": 'Bearer error="invalid_token"'},
        )
    try:
        message = await conversations.ask(resources, conversation, body.question, identity.token)
    except conversations.AlreadyAnsweringError as error:
        raise api_error(
            status.HTTP_409_CONFLICT,
            "already_answering",
            "The previous question is still being answered. Wait for it or cancel it.",
        ) from error
    except LimitReachedError as error:
        raise limit_error(status.HTTP_429_TOO_MANY_REQUESTS, error) from error
    except AiUnavailableError as error:
        logger.exception("Could not start answering")
        raise api_error(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "answering_unavailable",
            "Questions cannot be answered right now. Try again shortly.",
        ) from error
    return _response(message, [])


@router.get("/{conversation_id}/messages", responses=NOT_FOUND)
async def list_messages(
    conversation: OwnedConversation, resources: ResourcesDep
) -> list[MessageResponse]:
    messages = await conversations.list_messages(resources, conversation.id)
    claims = await conversations.load_claims(resources, messages)
    return [_response(message, claims[message.id]) for message in messages]


@router.get("/{conversation_id}/messages/{message_id}", responses=NOT_FOUND)
async def get_message(message: OwnedMessage, resources: ResourcesDep) -> MessageResponse:
    claims = await conversations.load_claims(resources, [message])
    return _response(message, claims[message.id])


@router.post(
    "/{conversation_id}/messages/{message_id}/cancel",
    status_code=status.HTTP_204_NO_CONTENT,
    responses=NOT_FOUND,
)
async def cancel_message(message: OwnedMessage, resources: ResourcesDep) -> None:
    """Stops answering. Nothing happens if the answer is already finished."""
    await conversations.cancel(resources, message.id)


@router.get(
    "/{conversation_id}/messages/{message_id}/events",
    response_class=EventSourceResponse,
    responses=NOT_FOUND,
)
async def stream_answer(
    message: OwnedMessage,
    resources: ResourcesDep,
    last_event_id: Annotated[str | None, Header(pattern=r"^\d+-\d+$")] = None,
) -> AsyncIterator[ServerSentEvent]:
    async for event_id, event in conversations.follow(resources, message, last_event_id):
        yield ServerSentEvent(id=event_id, event=resources.answers.name(event), data=event)


def _response(message: Message, claims: Sequence[Claim]) -> MessageResponse:
    return MessageResponse(
        id=message.id,
        conversation_id=message.conversation_id,
        question=message.question,
        status=message.status,
        claims=list(claims),
        chart=Chart.model_validate(message.chart) if message.chart else None,
        missing=message.missing,
        removed_claims=message.removed_claims,
        error_code=message.error_code,
        error_message=message.error_message,
        model=message.model,
        usage=message.usage,
        created_at=message.created_at,
    )
