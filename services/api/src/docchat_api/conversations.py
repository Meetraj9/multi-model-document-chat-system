from collections import defaultdict
from collections.abc import AsyncIterator, Sequence
from uuid import UUID, uuid4

from docchat_core.conversations import (
    ACTIVE_MESSAGE_STATUSES,
    Chart,
    Citation,
    Claim,
    Conversation,
    Message,
    MessageStatus,
    StoredCitation,
    TokenUsage,
)
from docchat_core.database import lock_owner
from docchat_core.events import (
    FIRST_EVENT_ID,
    AnswerEvent,
    ChartEvent,
    ClaimEvent,
    DoneEvent,
    ErrorEvent,
    RefusalEvent,
)
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from docchat_api.ai import AiUnavailableError
from docchat_api.limits import check_questions
from docchat_api.resources import Resources

NEW_TITLE = "New conversation"
_TITLE_LENGTH = 80


class AlreadyAnsweringError(Exception):
    pass


async def create_conversation(resources: Resources, *, owner_id: str) -> Conversation:
    conversation = Conversation(owner_id=owner_id, title=NEW_TITLE)
    async with resources.sessions.begin() as session:
        session.add(conversation)
    return conversation


async def list_conversations(
    resources: Resources, *, owner_id: str, limit: int, offset: int
) -> tuple[Sequence[Conversation], int]:
    owned = Conversation.owner_id == owner_id
    async with resources.sessions() as session:
        total = await session.scalar(select(func.count()).select_from(Conversation).where(owned))
        items = await session.scalars(
            select(Conversation)
            .where(owned)
            .order_by(Conversation.updated_at.desc(), Conversation.id)
            .limit(limit)
            .offset(offset)
        )
        return items.all(), total or 0


async def get_conversation(
    resources: Resources, *, owner_id: str, conversation_id: UUID
) -> Conversation | None:
    async with resources.sessions() as session:
        conversation: Conversation | None = await session.scalar(
            select(Conversation).where(
                Conversation.id == conversation_id, Conversation.owner_id == owner_id
            )
        )
        return conversation


async def delete_conversation(resources: Resources, conversation_id: UUID) -> None:
    async with resources.sessions.begin() as session:
        await session.execute(delete(Conversation).where(Conversation.id == conversation_id))


async def ask(
    resources: Resources, conversation: Conversation, question: str, user_token: str
) -> Message:
    """Stores the question and hands it to the AI service, which answers in the background."""
    owner_id = conversation.owner_id
    message = Message(id=uuid4(), conversation_id=conversation.id, question=question)
    try:
        async with resources.sessions.begin() as session:
            await lock_owner(session, owner_id)
            await check_questions(session, resources.settings, owner_id)
            # Counted from now, so that simultaneous questions cannot pass the limit together.
            session.add_all(
                [message, TokenUsage(message_id=message.id, owner_id=owner_id, tokens=0)]
            )
            await session.execute(
                update(Conversation)
                .where(Conversation.id == conversation.id)
                .values(
                    updated_at=func.now(),
                    title=question[:_TITLE_LENGTH]
                    if conversation.title == NEW_TITLE
                    else conversation.title,
                )
            )
    except IntegrityError as error:
        raise AlreadyAnsweringError from error
    try:
        await resources.ai.start_run(message.id, user_token)
    except AiUnavailableError:
        await _finish_queued(resources, message.id)
        raise
    return message


async def _finish_queued(resources: Resources, message_id: UUID) -> None:
    async with resources.sessions.begin() as session:
        await session.execute(
            update(Message)
            .where(Message.id == message_id, Message.status == MessageStatus.QUEUED)
            .values(
                status=MessageStatus.FAILED,
                error_code="answering_unavailable",
                error_message="Questions cannot be answered right now.",
            )
        )
        # A question that never started does not count against the user's limits.
        await session.execute(delete(TokenUsage).where(TokenUsage.message_id == message_id))


async def cancel(resources: Resources, message_id: UUID) -> None:
    async with resources.sessions.begin() as session:
        message = await session.scalar(
            update(Message)
            .where(Message.id == message_id, Message.status.in_(ACTIVE_MESSAGE_STATUSES))
            .values(status=MessageStatus.CANCELLED)
            .returning(Message)
        )
    if message is not None:
        await resources.answers.publish(message_id, _done(message))


async def list_messages(resources: Resources, conversation_id: UUID) -> Sequence[Message]:
    async with resources.sessions() as session:
        messages = await session.scalars(
            select(Message)
            .where(Message.conversation_id == conversation_id)
            .order_by(Message.created_at, Message.id)
        )
        return messages.all()


async def get_message(
    resources: Resources, conversation_id: UUID, message_id: UUID
) -> Message | None:
    async with resources.sessions() as session:
        message: Message | None = await session.scalar(
            select(Message).where(
                Message.id == message_id, Message.conversation_id == conversation_id
            )
        )
        return message


async def load_claims(resources: Resources, messages: Sequence[Message]) -> dict[UUID, list[Claim]]:
    citations: dict[tuple[UUID, int], list[Citation]] = defaultdict(list)
    async with resources.sessions() as session:
        for stored in await session.scalars(
            select(StoredCitation)
            .where(StoredCitation.message_id.in_([message.id for message in messages]))
            .order_by(StoredCitation.position)
        ):
            citations[stored.message_id, stored.claim].append(
                Citation.model_validate(stored.content)
            )
    return {
        message.id: [
            Claim(text=text, citations=citations[message.id, number])
            for number, text in enumerate(message.claims)
        ]
        for message in messages
    }


async def follow(
    resources: Resources, message: Message, last_event_id: str | None
) -> AsyncIterator[tuple[str, AnswerEvent]]:
    """Every event of an answer, live or afterwards. Events with the same position repeat."""
    position = last_event_id or FIRST_EVENT_ID
    block_ms = round(resources.settings.event_poll_seconds * 1000)
    while True:
        current = await get_message(resources, message.conversation_id, message.id)
        if current is None:
            return
        # Checked before reading, so the last events of a finished answer are not missed.
        finished = current.status not in ACTIVE_MESSAGE_STATUSES
        received = False
        async for event_id, event in resources.answers.read(
            message.id, position, None if finished else block_ms
        ):
            received = True
            position = event_id
            yield event_id, event
            if isinstance(event, DoneEvent | ErrorEvent):
                return
        if finished and not received:
            # The live events are gone, so the stored answer is sent instead.
            async for event in _stored(resources, current):
                yield position, event
            return


async def _stored(resources: Resources, message: Message) -> AsyncIterator[AnswerEvent]:
    claims = (await load_claims(resources, [message]))[message.id]
    for number, claim in enumerate(claims):
        yield ClaimEvent(position=number, text=claim.text, citations=claim.citations)
    if message.chart:
        yield ChartEvent(chart=Chart.model_validate(message.chart))
    if message.missing:
        yield RefusalEvent(reason=message.missing)
    if message.status is MessageStatus.FAILED:
        yield ErrorEvent(code=message.error_code or "", message=message.error_message or "")
    else:
        yield _done(message)


def _done(message: Message) -> DoneEvent:
    return DoneEvent(
        outcome=message.status, removed_claims=message.removed_claims, usage=message.usage
    )
