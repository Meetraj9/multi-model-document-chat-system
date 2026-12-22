"""Usage and processing across all users, for administrators."""

from datetime import UTC, datetime, timedelta

from docchat_core.conversations import Conversation, Message, MessageStatus
from docchat_core.database import SessionFactory
from docchat_core.documents import Document, DocumentStatus, Page, PageStatus
from docchat_core.usage import ModelUsage
from pydantic import BaseModel
from sqlalchemy import func, select


class QuestionUsage(BaseModel):
    asked: int
    answered: int
    refused: int
    declined: int
    failed: int
    input_tokens: int
    output_tokens: int
    cost_usd: float
    median_seconds: float | None


class ProcessingUsage(BaseModel):
    documents: int
    failed_documents: int
    pages: int
    failed_pages: int
    median_page_seconds: float | None
    # The model reading documents' details and the regions users asked for.
    model_calls: int
    model_cost_usd: float


class UserUsage(BaseModel):
    user_id: str
    questions: int
    tokens: int
    cost_usd: float
    documents: int
    pages: int
    reading_cost_usd: float


class UsageReport(BaseModel):
    since: datetime
    questions: QuestionUsage
    processing: ProcessingUsage
    users: list[UserUsage]


async def usage_report(sessions: SessionFactory, hours: int) -> UsageReport:
    since = datetime.now(UTC) - timedelta(hours=hours)
    async with sessions() as session:
        messages = select(Message).where(Message.created_at >= since).subquery()
        status_counts = dict(
            (
                await session.execute(
                    select(messages.c.status, func.count()).group_by(messages.c.status)
                )
            ).all()
        )
        totals = (
            await session.execute(
                select(
                    func.coalesce(func.sum(messages.c.input_tokens), 0),
                    func.coalesce(func.sum(messages.c.output_tokens), 0),
                    func.coalesce(func.sum(messages.c.cost_usd), 0),
                    func.percentile_cont(0.5).within_group(messages.c.duration_ms),
                ).where(messages.c.status.in_(_FINISHED))
            )
        ).one()
        documents = select(Document).where(Document.created_at >= since).subquery()
        processing = (
            await session.execute(
                select(
                    func.count(func.distinct(documents.c.id)),
                    func.count(func.distinct(documents.c.id)).filter(
                        documents.c.status == DocumentStatus.FAILED
                    ),
                    func.count(Page.number),
                    func.count(Page.number).filter(Page.status == PageStatus.FAILED),
                    func.percentile_cont(0.5).within_group(Page.duration_ms),
                ).select_from(documents.outerjoin(Page, Page.document_id == documents.c.id))
            )
        ).one()
        by_user_questions = {
            owner: (count, tokens, cost)
            for owner, count, tokens, cost in await session.execute(
                select(
                    Conversation.owner_id,
                    func.count(Message.id),
                    func.coalesce(func.sum(Message.input_tokens + Message.output_tokens), 0),
                    func.coalesce(func.sum(Message.cost_usd), 0),
                )
                .join(Message, Message.conversation_id == Conversation.id)
                .where(Message.created_at >= since)
                .group_by(Conversation.owner_id)
            )
        }
        reading = {
            owner: (calls, cost)
            for owner, calls, cost in await session.execute(
                select(
                    ModelUsage.owner_id,
                    func.coalesce(func.sum(ModelUsage.calls), 0),
                    func.coalesce(func.sum(ModelUsage.cost_usd), 0),
                )
                .where(ModelUsage.created_at >= since)
                .group_by(ModelUsage.owner_id)
            )
        }
        by_user_documents = {
            owner: (count, pages)
            for owner, count, pages in await session.execute(
                select(
                    Document.owner_id,
                    func.count(Document.id),
                    func.coalesce(func.sum(Document.page_count), 0),
                )
                .where(Document.created_at >= since)
                .group_by(Document.owner_id)
            )
        }
    users = [
        UserUsage(
            user_id=owner,
            questions=by_user_questions.get(owner, (0, 0, 0.0))[0],
            tokens=by_user_questions.get(owner, (0, 0, 0.0))[1],
            cost_usd=float(by_user_questions.get(owner, (0, 0, 0.0))[2]),
            documents=by_user_documents.get(owner, (0, 0))[0],
            pages=by_user_documents.get(owner, (0, 0))[1],
            reading_cost_usd=float(reading.get(owner, (0, 0.0))[1]),
        )
        for owner in sorted(by_user_questions.keys() | by_user_documents.keys() | reading.keys())
    ]
    input_tokens, output_tokens, cost, median_ms = totals
    count, failed_count, pages, failed_pages, median_page_ms = processing
    return UsageReport(
        since=since,
        questions=QuestionUsage(
            asked=sum(status_counts.values()),
            answered=sum(status_counts.get(status, 0) for status in _ANSWERED),
            refused=status_counts.get(MessageStatus.REFUSED, 0),
            declined=status_counts.get(MessageStatus.DECLINED, 0),
            failed=status_counts.get(MessageStatus.FAILED, 0),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            cost_usd=float(cost),
            median_seconds=median_ms / 1000 if median_ms is not None else None,
        ),
        processing=ProcessingUsage(
            documents=count,
            failed_documents=failed_count,
            pages=pages,
            failed_pages=failed_pages,
            median_page_seconds=median_page_ms / 1000 if median_page_ms is not None else None,
            model_calls=sum(calls for calls, _ in reading.values()),
            model_cost_usd=float(sum(cost for _, cost in reading.values())),
        ),
        users=users,
    )


_ANSWERED = (MessageStatus.ANSWERED, MessageStatus.PARTLY_ANSWERED)
_FINISHED = (
    *_ANSWERED,
    MessageStatus.REFUSED,
    MessageStatus.DECLINED,
    MessageStatus.FAILED,
)
