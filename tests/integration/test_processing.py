import asyncio
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from io import BytesIO
from uuid import UUID, uuid4

import pypdfium2 as pdfium
import pytest
from docchat_core.database import SessionFactory
from docchat_core.documents import Document, DocumentStatus, MediaType
from docchat_core.storage import FileStorage, StorageError
from docchat_worker.documents import inspect_document, release_stale_documents

STALE_AFTER = timedelta(minutes=5)


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=1) as executor:
        yield executor


async def add_document(
    sessions: SessionFactory,
    *,
    status: DocumentStatus = DocumentStatus.UPLOADED,
    attempts: int = 0,
    age: timedelta = timedelta(0),
) -> UUID:
    document_id = uuid4()
    async with sessions.begin() as session:
        session.add(
            Document(
                id=document_id,
                owner_id="owner",
                filename="a.pdf",
                media_type=MediaType.PDF,
                size_bytes=1,
                sha256="0" * 64,
                storage_key=f"tests/{document_id}",
                status=status,
                attempts=attempts,
                updated_at=datetime.now(UTC) - age,
            )
        )
    return document_id


async def load(sessions: SessionFactory, document_id: UUID) -> Document:
    async with sessions() as session:
        return await session.get_one(Document, document_id)


async def test_delivering_a_task_twice_processes_the_document_once(
    sessions: SessionFactory, storage: FileStorage, executor: ThreadPoolExecutor
) -> None:
    document_id = await add_document(sessions)
    pdf = pdfium.PdfDocument.new()
    pdf.new_page(100, 100)
    body = BytesIO()
    pdf.save(body)
    body.seek(0)
    await storage.upload(f"tests/{document_id}", body, MediaType.PDF)

    await asyncio.gather(
        *(inspect_document(sessions, storage, executor, document_id) for _ in range(2))
    )

    document = await load(sessions, document_id)
    assert document.status is DocumentStatus.INSPECTED
    assert document.page_count == 1
    assert document.attempts == 1


async def test_a_storage_failure_leaves_the_document_for_the_sweep(
    sessions: SessionFactory, storage: FileStorage, executor: ThreadPoolExecutor
) -> None:
    document_id = await add_document(sessions)
    with pytest.raises(StorageError):
        await inspect_document(sessions, storage, executor, document_id)
    assert (await load(sessions, document_id)).status is DocumentStatus.INSPECTING


async def test_sweep_releases_only_stale_documents_and_gives_up_eventually(
    sessions: SessionFactory,
) -> None:
    old = STALE_AFTER * 2
    lost_job = await add_document(sessions, age=old)
    crashed = await add_document(sessions, status=DocumentStatus.INSPECTING, attempts=1, age=old)
    exhausted = await add_document(sessions, status=DocumentStatus.INSPECTING, attempts=3, age=old)
    active = await add_document(sessions, status=DocumentStatus.INSPECTING, attempts=1)
    done = await add_document(sessions, status=DocumentStatus.INSPECTED, age=old)

    released = await release_stale_documents(sessions, stale_after=STALE_AFTER, max_attempts=3)

    assert set(released) == {lost_job, crashed}
    assert (await load(sessions, crashed)).status is DocumentStatus.UPLOADED
    failed = await load(sessions, exhausted)
    assert (failed.status, failed.error_code) == (DocumentStatus.FAILED, "processing_failed")
    assert (await load(sessions, active)).status is DocumentStatus.INSPECTING
    assert (await load(sessions, done)).status is DocumentStatus.INSPECTED
    assert not await release_stale_documents(sessions, stale_after=STALE_AFTER, max_attempts=3)
