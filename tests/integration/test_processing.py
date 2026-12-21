import asyncio
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import cast
from uuid import UUID, uuid4

import pypdfium2 as pdfium
import pytest
from docchat_core.content import ElementContent, Region
from docchat_core.database import SessionFactory
from docchat_core.documents import (
    Document,
    DocumentStatus,
    Element,
    ElementKind,
    MediaType,
    Page,
    PageMethod,
    PageStatus,
    document_prefix,
)
from docchat_core.events import DocumentEvent, IngestionEvents
from docchat_core.queue import TaskName
from docchat_core.settings import CoreSettings
from docchat_core.storage import FileStorage, Folder, StorageError
from docchat_worker.ingestion import Ingestion
from docchat_worker.parsing import PageParser, ParsedPage
from docchat_worker.settings import WorkerSettings
from redis.asyncio import Redis
from sqlalchemy import delete, select, update
from taskiq import InMemoryBroker
from taskiq.message import BrokerMessage


class RecordingBroker(InMemoryBroker):
    def __init__(self) -> None:
        super().__init__()
        self.jobs: list[BrokerMessage] = []

    async def kick(self, message: BrokerMessage) -> None:
        self.jobs.append(message)

    def take_page_batches(self) -> list[list[int]]:
        batches = [
            self.formatter.loads(job.message).kwargs["numbers"]
            for job in self.jobs
            if job.task_name == TaskName.PARSE_PAGES
        ]
        self.jobs.clear()
        return batches


@dataclass
class StubParser:
    unreadable: set[int] = field(default_factory=set)
    extra_pages: int = 0
    parsed: list[int] = field(default_factory=list)

    def parse(self, path: Path, media_type: MediaType, numbers: list[int]) -> list[ParsedPage]:
        self.parsed += numbers
        produced = [*numbers, *range(numbers[-1] + 1, numbers[-1] + 1 + self.extra_pages)]
        return [parsed_page(number) for number in produced if number not in self.unreadable]


def parsed_page(number: int) -> ParsedPage:
    return ParsedPage(
        number=number,
        method=PageMethod.DIGITAL,
        width=100,
        height=100,
        image=b"image",
        elements=[
            ElementContent(
                kind=ElementKind.TEXT,
                text=f"page {number}",
                region=Region(left=0, top=0, right=1, bottom=1),
            )
        ],
    )


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=2) as executor:
        yield executor


@pytest.fixture
async def events(settings: CoreSettings) -> AsyncIterator[IngestionEvents]:
    redis = Redis.from_url(str(settings.redis_url))
    yield IngestionEvents(redis)
    await redis.aclose()


@pytest.fixture
def parser() -> StubParser:
    return StubParser()


@pytest.fixture
def broker() -> RecordingBroker:
    return RecordingBroker()


@pytest.fixture
async def ingestion(
    sessions: SessionFactory,
    storage: FileStorage,
    events: IngestionEvents,
    broker: RecordingBroker,
    parser: StubParser,
    executor: ThreadPoolExecutor,
) -> AsyncIterator[Ingestion]:
    yield Ingestion(
        settings=WorkerSettings(page_batch_size=2, max_attempts=3),
        sessions=sessions,
        storage=storage,
        events=events,
        broker=broker,
        parser=cast(PageParser, parser),
        executor=executor,
    )
    async with sessions.begin() as session:
        ids = list(await session.scalars(delete(Document).returning(Document.id)))
    for document_id in ids:
        await storage.delete_folder(document_prefix(document_id))


async def add_document(
    ingestion: Ingestion, *, pages: int = 1, media_type: MediaType = MediaType.PDF
) -> UUID:
    document = Document(
        id=uuid4(),
        owner_id="owner",
        filename="a",
        media_type=media_type,
        size_bytes=1,
        sha256="0" * 64,
    )
    body = BytesIO(b"<!doctype html><p>text</p>")
    if media_type is MediaType.PDF:
        pdf = pdfium.PdfDocument.new()
        for _ in range(pages):
            pdf.new_page(100, 100)
        body = BytesIO()
        pdf.save(body)
    await ingestion.storage.upload(document.original_key, body, media_type)
    async with ingestion.sessions.begin() as session:
        session.add(document)
    return document.id


async def load(ingestion: Ingestion, document_id: UUID) -> tuple[Document, list[Page]]:
    async with ingestion.sessions() as session:
        document = await session.get_one(Document, document_id)
        pages = await session.scalars(
            select(Page).where(Page.document_id == document_id).order_by(Page.number)
        )
        return document, list(pages)


async def make_stale(ingestion: Ingestion) -> None:
    old = datetime.now(UTC) - ingestion.settings.stale_after * 2
    async with ingestion.sessions.begin() as session:
        await session.execute(update(Document).values(updated_at=old))
        await session.execute(update(Page).values(updated_at=old))


async def test_a_document_is_parsed_in_batches_and_completed_once(
    ingestion: Ingestion, broker: RecordingBroker, parser: StubParser, events: IngestionEvents
) -> None:
    document_id = await add_document(ingestion, pages=5)
    await asyncio.gather(*(ingestion.process_document(document_id) for _ in range(2)))
    batches = broker.take_page_batches()
    assert {tuple(batch) for batch in batches} == {(1, 2), (3, 4), (5,)}

    # Every batch is delivered twice and all of them finish together.
    await asyncio.gather(*(ingestion.parse_pages(document_id, batch) for batch in batches * 2))

    document, pages = await load(ingestion, document_id)
    assert (document.status, document.attempts) == (DocumentStatus.COMPLETED, 1)
    assert [(page.status, page.attempts) for page in pages] == [(PageStatus.PARSED, 1)] * 5
    assert sorted(parser.parsed) == [1, 2, 3, 4, 5]
    async with ingestion.sessions() as session:
        texts = await session.scalars(
            select(Element.text)
            .where(Element.document_id == document_id)
            .order_by(Element.page_number)
        )
        assert list(texts) == [f"page {number}" for number in range(1, 6)]
    published = [event async for _, event in events.read(document_id, "0-0", 100)]
    completed = DocumentEvent(status=DocumentStatus.COMPLETED, page_count=5)
    assert published.count(completed) == 1


async def test_only_unfinished_pages_are_parsed_again_after_a_crash(
    ingestion: Ingestion, broker: RecordingBroker, parser: StubParser
) -> None:
    document_id = await add_document(ingestion, pages=4)
    await ingestion.process_document(document_id)
    broker.take_page_batches()
    await ingestion.parse_pages(document_id, [1, 2])
    assert await ingestion._claim_pages(document_id, [3]) is not None
    parser.parsed.clear()

    await ingestion.release_stale_work()
    assert not broker.jobs
    await make_stale(ingestion)
    await ingestion.release_stale_work()
    await ingestion.process_document(document_id)
    batches = broker.take_page_batches()
    # Page 3 was running when the worker died, so it is not batched with others.
    assert batches == [[4], [3]]
    for batch in batches:
        await ingestion.parse_pages(document_id, batch)

    document, pages = await load(ingestion, document_id)
    assert document.status is DocumentStatus.COMPLETED
    assert sorted(parser.parsed) == [3, 4]
    assert [page.attempts for page in pages] == [1, 1, 2, 1]


async def test_a_page_that_keeps_killing_the_worker_is_given_up(
    ingestion: Ingestion, broker: RecordingBroker
) -> None:
    document_id = await add_document(ingestion, pages=2)
    await ingestion.process_document(document_id)
    await ingestion.parse_pages(document_id, [1])
    for _ in range(ingestion.settings.max_attempts):
        assert await ingestion._claim_pages(document_id, [2]) is not None
        await make_stale(ingestion)
        await ingestion.release_stale_work()

    document, pages = await load(ingestion, document_id)
    assert document.status is DocumentStatus.COMPLETED_WITH_ISSUES
    assert (pages[1].status, pages[1].error_code) == (PageStatus.FAILED, "processing_failed")


async def test_a_bad_page_is_named_and_the_rest_are_kept(
    ingestion: Ingestion, parser: StubParser
) -> None:
    parser.unreadable = {2}
    document_id = await add_document(ingestion, pages=2)
    await ingestion.process_document(document_id)
    await ingestion.parse_pages(document_id, [1, 2])

    document, pages = await load(ingestion, document_id)
    assert document.status is DocumentStatus.COMPLETED_WITH_ISSUES
    assert [(page.number, page.error_code) for page in pages] == [(1, None), (2, "unreadable_page")]


async def test_a_document_without_readable_pages_fails(
    ingestion: Ingestion, parser: StubParser
) -> None:
    parser.unreadable = {1}
    document_id = await add_document(ingestion)
    await ingestion.process_document(document_id)
    await ingestion.parse_pages(document_id, [1])
    document, _ = await load(ingestion, document_id)
    assert (document.status, document.error_code) == (DocumentStatus.FAILED, "no_readable_pages")


async def test_html_becomes_as_many_pages_as_it_renders_to(
    ingestion: Ingestion, parser: StubParser
) -> None:
    parser.extra_pages = 2
    document_id = await add_document(ingestion, media_type=MediaType.HTML)
    await ingestion.process_document(document_id)
    await ingestion.parse_pages(document_id, [1])
    document, pages = await load(ingestion, document_id)
    assert (document.status, document.page_count) == (DocumentStatus.COMPLETED, 3)
    assert [page.number for page in pages] == [1, 2, 3]


async def test_deleting_a_document_while_it_is_parsed_leaves_nothing_behind(
    ingestion: Ingestion, storage: FileStorage, tmp_path: Path
) -> None:
    document_id = await add_document(ingestion)
    await ingestion.process_document(document_id)
    claimed = await ingestion._claim_pages(document_id, [1])
    assert claimed is not None
    async with ingestion.sessions.begin() as session:
        await session.execute(delete(Document).where(Document.id == document_id))

    assert not await ingestion._save_pages(document_id, [1], [parsed_page(1)], 1)
    await ingestion.parse_pages(document_id, [1])
    async with ingestion.sessions() as session:
        assert await session.scalar(select(Page).where(Page.document_id == document_id)) is None


async def test_a_storage_failure_leaves_the_document_for_the_sweep(ingestion: Ingestion) -> None:
    document_id = await add_document(ingestion)
    await ingestion.storage.delete_folder(document_prefix(document_id))
    with pytest.raises(StorageError):
        await ingestion.process_document(document_id)
    document, _ = await load(ingestion, document_id)
    assert document.status is DocumentStatus.INSPECTING


async def test_sweep_requeues_lost_documents_and_gives_up_eventually(
    ingestion: Ingestion, broker: RecordingBroker
) -> None:
    document_id = await add_document(ingestion)
    await ingestion.release_stale_work()
    assert not broker.jobs
    for _ in range(ingestion.settings.max_attempts):
        await make_stale(ingestion)
        await ingestion.release_stale_work()
        assert len(broker.jobs) == 1
        broker.jobs.clear()
        assert await ingestion._claim_document(document_id) is not None
    await make_stale(ingestion)
    await ingestion.release_stale_work()
    assert not broker.jobs
    document, _ = await load(ingestion, document_id)
    assert (document.status, document.error_code) == (DocumentStatus.FAILED, "processing_failed")


@dataclass
class StubStorage:
    folders: list[Folder]
    deleted: list[str] = field(default_factory=list)

    async def list_folders(self, key: str, *, after: str, limit: int) -> list[Folder]:
        return [folder for folder in self.folders if folder.path.name > after][:limit]

    async def delete_folder(self, key: str) -> None:
        self.deleted.append(key)


async def test_only_old_files_without_a_document_are_deleted(ingestion: Ingestion) -> None:
    known, orphan, recent = await add_document(ingestion), uuid4(), uuid4()
    now = datetime.now(UTC)

    def folder(document_id: UUID, age: timedelta) -> Folder:
        path = PurePosixPath("/", document_prefix(document_id))
        return Folder.model_validate({"FullPath": path, "Crtime": now - age})

    old = ingestion.settings.orphan_after * 2
    folders = [folder(known, old), folder(orphan, old), folder(recent, timedelta(0))]
    # A stub, because the real store also holds files of the running application.
    storage = StubStorage(sorted(folders, key=lambda item: item.path.name))
    cleaner = replace(ingestion, storage=cast(FileStorage, storage))
    assert await cleaner.delete_orphaned_files() == 1
    assert storage.deleted == [document_prefix(orphan)]
