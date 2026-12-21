import asyncio
import logging
from concurrent.futures import Executor
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from docchat_core.database import SessionFactory
from docchat_core.documents import Document, DocumentStatus
from docchat_core.storage import FileStorage
from sqlalchemy import case, func, update

from docchat_worker.inspection import DocumentRejectedError, count_pages

logger = logging.getLogger(__name__)


async def _claim(sessions: SessionFactory, document_id: UUID) -> Document | None:
    async with sessions.begin() as session:
        document: Document | None = await session.scalar(
            update(Document)
            .where(Document.id == document_id, Document.status == DocumentStatus.UPLOADED)
            .values(status=DocumentStatus.INSPECTING, attempts=Document.attempts + 1)
            .returning(Document)
        )
        return document


async def _finish(
    sessions: SessionFactory,
    document_id: UUID,
    *,
    page_count: int | None = None,
    error: DocumentRejectedError | None = None,
) -> None:
    async with sessions.begin() as session:
        await session.execute(
            update(Document)
            .where(Document.id == document_id, Document.status == DocumentStatus.INSPECTING)
            .values(
                status=DocumentStatus.FAILED if error else DocumentStatus.INSPECTED,
                page_count=page_count,
                error_code=error.code if error else None,
                error_message=error.message if error else None,
            )
        )


async def inspect_document(
    sessions: SessionFactory, storage: FileStorage, executor: Executor, document_id: UUID
) -> None:
    document = await _claim(sessions, document_id)
    if document is None:
        logger.info("Skipping %s: already handled or removed", document_id)
        return

    with TemporaryDirectory() as directory:
        path = Path(directory) / "original"
        await storage.download(document.storage_key, path)
        try:
            page_count = await asyncio.get_running_loop().run_in_executor(
                executor, count_pages, path, document.media_type
            )
        except DocumentRejectedError as error:
            logger.info("Rejected %s: %s", document_id, error.code)
            await _finish(sessions, document_id, error=error)
            return
    await _finish(sessions, document_id, page_count=page_count)


async def release_stale_documents(
    sessions: SessionFactory, *, stale_after: timedelta, max_attempts: int
) -> list[UUID]:
    exhausted = Document.attempts >= max_attempts
    async with sessions.begin() as session:
        rows = await session.execute(
            update(Document)
            .where(
                Document.status.in_([DocumentStatus.UPLOADED, DocumentStatus.INSPECTING]),
                Document.updated_at < func.now() - stale_after,
            )
            .values(
                status=case(
                    (exhausted, DocumentStatus.FAILED.value), else_=DocumentStatus.UPLOADED.value
                ),
                error_code=case((exhausted, "processing_failed"), else_=None),
                error_message=case(
                    (exhausted, "Processing failed repeatedly. Try uploading the file again."),
                    else_=None,
                ),
            )
            .returning(Document.id, Document.status)
        )
        return [row.id for row in rows if row.status == DocumentStatus.UPLOADED]
