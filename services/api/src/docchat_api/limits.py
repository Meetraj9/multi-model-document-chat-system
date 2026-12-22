"""Per-user limits, checked under the user's lock so that simultaneous requests pass one by one."""

from datetime import UTC, datetime, timedelta

from docchat_core.conversations import TokenUsage
from docchat_core.documents import Document, DocumentStatus
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from docchat_api.settings import ApiSettings

PERIOD = timedelta(hours=24)
_IN_PROGRESS = (
    DocumentStatus.UPLOADED,
    DocumentStatus.INSPECTING,
    DocumentStatus.PARSING,
    DocumentStatus.BUILDING_TABLES,
    DocumentStatus.INDEXING,
)


class LimitReachedError(Exception):
    def __init__(self, code: str, message: str, resets_at: datetime | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.resets_at = resets_at


async def check_documents(session: AsyncSession, settings: ApiSettings, owner_id: str) -> None:
    row = (
        await session.execute(
            select(
                func.count(),
                func.count().filter(Document.status.in_(_IN_PROGRESS)),
            ).where(Document.owner_id == owner_id)
        )
    ).one()
    total, active = row
    if total >= settings.max_documents_per_user:
        raise LimitReachedError(
            "document_limit_reached",
            f"You have {total} documents, the most allowed. Delete one to upload another.",
        )
    if active >= settings.max_active_documents_per_user:
        raise LimitReachedError(
            "too_many_in_progress",
            f"{active} of your documents are still being processed, the most at one time. "
            "Upload this one when one of them has finished.",
        )


async def check_questions(session: AsyncSession, settings: ApiSettings, owner_id: str) -> None:
    rows = (
        await session.execute(
            select(TokenUsage.created_at, TokenUsage.tokens)
            .where(TokenUsage.owner_id == owner_id, TokenUsage.created_at > func.now() - PERIOD)
            .order_by(TokenUsage.created_at)
        )
    ).all()
    questions = settings.daily_questions_per_user
    if len(rows) >= questions:
        frees = rows[len(rows) - questions].created_at + PERIOD
        raise LimitReachedError(
            "daily_question_limit_reached",
            f"You have asked {len(rows)} questions in the last 24 hours, the most allowed. "
            f"You can ask again at {_time(frees)}.",
            frees,
        )
    tokens = settings.daily_tokens_per_user
    used = sum(row.tokens for row in rows)
    if used < tokens:
        return
    left = used
    for row in rows:
        left -= row.tokens
        if left < tokens:
            frees = row.created_at + PERIOD
            break
    raise LimitReachedError(
        "daily_token_limit_reached",
        f"Your questions used {used:,} model tokens in the last 24 hours, and {tokens:,} are "
        f"allowed. You can ask again at {_time(frees)}.",
        frees,
    )


def _time(moment: datetime) -> str:
    return f"{moment.astimezone(UTC):%Y-%m-%d %H:%M} UTC"
