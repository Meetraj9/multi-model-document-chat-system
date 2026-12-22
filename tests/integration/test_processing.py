import asyncio
from collections.abc import AsyncIterator, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import cast
from uuid import UUID, uuid4

import pypdfium2 as pdfium
import pytest
from docchat_core.chunks import Chunk
from docchat_core.content import ElementContent, ElementKind, Region
from docchat_core.database import SessionFactory
from docchat_core.documents import (
    Document,
    DocumentDetail,
    DocumentIssue,
    DocumentStatus,
    Element,
    MediaType,
    ModelReading,
    Page,
    PageMethod,
    PageStatus,
    document_prefix,
)
from docchat_core.embedding import EmbeddingClient, EmbeddingError, EmbeddingsResponse
from docchat_core.events import DocumentEvent, IngestionEvents
from docchat_core.index import ChunkIndex
from docchat_core.issues import Issue, IssueKind
from docchat_core.model_limits import SharedRateLimiter, TokenCounter
from docchat_core.queue import TaskName
from docchat_core.search import search_passages
from docchat_core.settings import CoreSettings
from docchat_core.storage import FileStorage, Folder, StorageError
from docchat_core.usage import ModelPurpose, ModelUsage
from docchat_worker.details import Detail, DetailsReader, PageText
from docchat_worker.indexing import DocumentIndexer
from docchat_worker.ingestion import Deleted, Ingestion
from docchat_worker.parsing import PageParser, PagePreview, ParsedPage
from docchat_worker.reuse import PageReuse
from docchat_worker.settings import WorkerSettings
from docchat_worker.vision import VisionReader
from PIL import Image
from redis.asyncio import Redis
from sqlalchemy import delete, select, update
from taskiq import InMemoryBroker
from taskiq.message import BrokerMessage

from .stubs import StubEmbedder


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
    version: str = "1"
    # What each page shows. By default every page of every test is different.
    contents: dict[int, str] = field(default_factory=dict)
    run: str = field(default_factory=lambda: uuid4().hex)
    # Pages that also show a figure.
    figures: set[int] = field(default_factory=set)

    def preview(
        self, path: Path, media_type: MediaType, numbers: list[int]
    ) -> dict[int, PagePreview]:
        if media_type is MediaType.HTML:
            return {}
        return {
            number: PagePreview(Image.new("RGB", (1, 1)), "text", self.key(number), None)
            for number in numbers
        }

    def key(self, number: int) -> str:
        shown = self.contents.get(number, f"{self.run}/{number}")
        return sha256(f"{self.version}/{shown}".encode()).hexdigest()

    def parse(
        self, path: Path, media_type: MediaType, previews: dict[int, PagePreview]
    ) -> list[ParsedPage]:
        numbers = list(previews) or list(range(1, 2 + self.extra_pages))
        self.parsed += numbers
        return [
            replace(
                parsed_page(number, figure=number in self.figures),
                content_key=self.key(number) if previews else None,
            )
            for number in numbers
            if number not in self.unreadable
        ]


def parsed_page(number: int, *, figure: bool = False) -> ParsedPage:
    text = ElementContent(
        kind=ElementKind.TEXT,
        text=f"page {number}",
        region=Region(left=0, top=0, right=1, bottom=0.5),
    )
    chart = ElementContent(
        kind=ElementKind.FIGURE, text="", region=Region(left=0, top=0.5, right=1, bottom=1)
    )
    return ParsedPage(
        number=number,
        method=PageMethod.DIGITAL,
        width=100,
        height=100,
        image=b"image",
        elements=[text, chart] if figure else [text],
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
    embedder: StubEmbedder,
    index: ChunkIndex,
) -> AsyncIterator[Ingestion]:
    settings = WorkerSettings(
        page_batch_size=2, max_attempts=3, index_batch_size=2, max_queued_pages_per_user=100
    )
    yield Ingestion(
        settings=settings,
        sessions=sessions,
        storage=storage,
        events=events,
        broker=broker,
        parser=cast(PageParser, parser),
        executor=executor,
        reuse=PageReuse(sessions, storage),
        indexer=DocumentIndexer(
            settings, sessions, storage, cast(EmbeddingClient, embedder), index
        ),
        index=index,
    )
    async with sessions.begin() as session:
        ids = list(await session.scalars(delete(Document).returning(Document.id)))
    for document_id in ids:
        await storage.delete_folder(document_prefix(document_id))


async def add_document(
    ingestion: Ingestion,
    *,
    pages: int = 1,
    media_type: MediaType = MediaType.PDF,
    owner: str = "owner",
    sha256: str | None = None,
) -> UUID:
    document = Document(
        id=uuid4(),
        owner_id=owner,
        filename="a",
        media_type=media_type,
        size_bytes=1,
        sha256=sha256 or uuid4().hex * 2,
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


async def process(ingestion: Ingestion, document_id: UUID) -> None:
    broker = cast(RecordingBroker, ingestion.broker)
    broker.jobs.clear()
    await ingestion.process_document(document_id)
    while batches := broker.take_page_batches():
        for batch in batches:
            await ingestion.parse_pages(document_id, batch)
            await asyncio.gather(*ingestion.indexing_ahead)
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)


async def load(ingestion: Ingestion, document_id: UUID) -> tuple[Document, list[Page]]:
    async with ingestion.sessions() as session:
        document = await session.get_one(Document, document_id)
        pages = await session.scalars(
            select(Page).where(Page.document_id == document_id).order_by(Page.number)
        )
        return document, list(pages)


async def make_stale(ingestion: Ingestion) -> None:
    settings = ingestion.settings
    old = datetime.now(UTC) - max(settings.stale_after, settings.requeue_after) * 2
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
    assert [job.task_name for job in broker.jobs] == [TaskName.BUILD_TABLES]
    broker.jobs.clear()
    await asyncio.gather(*(ingestion.build_tables(document_id) for _ in range(2)))
    assert [job.task_name for job in broker.jobs] == [TaskName.INDEX_DOCUMENT]
    await asyncio.gather(*(ingestion.index_document(document_id) for _ in range(2)))

    document, pages = await load(ingestion, document_id)
    assert document.status is DocumentStatus.COMPLETED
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
    assert batches == [[3], [4]]
    for batch in batches:
        await ingestion.parse_pages(document_id, batch)
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)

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
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)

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
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)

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
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)
    document, _ = await load(ingestion, document_id)
    assert (document.status, document.error_code) == (DocumentStatus.FAILED, "no_readable_pages")


async def test_html_becomes_as_many_pages_as_it_renders_to(
    ingestion: Ingestion, parser: StubParser
) -> None:
    parser.extra_pages = 2
    document_id = await add_document(ingestion, media_type=MediaType.HTML)
    await ingestion.process_document(document_id)
    await ingestion.parse_pages(document_id, [1])
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)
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

    saved = await ingestion._save_pages(document_id, [1], [parsed_page(1)], set(), 1)
    assert isinstance(saved, Deleted)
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


async def test_a_lost_table_job_is_queued_again(
    ingestion: Ingestion, broker: RecordingBroker
) -> None:
    document_id = await add_document(ingestion)
    await ingestion.process_document(document_id)
    await ingestion.parse_pages(document_id, [1])
    broker.jobs.clear()
    await make_stale(ingestion)
    await ingestion.release_stale_work()
    await ingestion.process_document(document_id)
    assert [job.task_name for job in broker.jobs] == [
        TaskName.PROCESS_DOCUMENT,
        TaskName.BUILD_TABLES,
    ]


@pytest.mark.parametrize("media_type", [MediaType.PDF, MediaType.HTML])
async def test_the_same_file_from_another_user_is_not_parsed_again(
    ingestion: Ingestion, parser: StubParser, media_type: MediaType
) -> None:
    parser.extra_pages = 2
    first = await add_document(
        ingestion, pages=3, media_type=media_type, owner="a", sha256="1" * 64
    )
    await process(ingestion, first)
    parser.parsed.clear()
    second = await add_document(
        ingestion, pages=3, media_type=media_type, owner="b", sha256="1" * 64
    )
    await process(ingestion, second)

    document, pages = await load(ingestion, second)
    assert document.status is DocumentStatus.COMPLETED
    assert [(page.number, page.reused) for page in pages] == [(1, True), (2, True), (3, True)]
    assert parser.parsed == []

    # Nothing is shared, so removing one copy cannot damage the other.
    async with ingestion.sessions.begin() as session:
        await session.execute(delete(Document).where(Document.id == first))
    await ingestion.storage.delete_folder(document_prefix(first))
    _, pages = await load(ingestion, second)
    for page in pages:
        assert b"".join([part async for part in ingestion.storage.stream(page.image_key)])
    async with ingestion.sessions() as session:
        elements = await session.scalars(select(Element).where(Element.document_id == second))
        assert len(list(elements)) == 3


@pytest.mark.parametrize("media_type", [MediaType.PDF, MediaType.HTML])
async def test_a_file_that_is_still_being_indexed_is_reused(
    ingestion: Ingestion, parser: StubParser, embedder: StubEmbedder, media_type: MediaType
) -> None:
    embedder.is_down = True
    first = await add_document(ingestion, media_type=media_type, sha256="4" * 64)
    with pytest.raises(EmbeddingError):
        await process(ingestion, first)
    embedder.is_down = False
    parser.parsed.clear()
    second = await add_document(ingestion, media_type=media_type, owner="b", sha256="4" * 64)
    await process(ingestion, second)
    assert parser.parsed == []
    assert all(page.reused for page in (await load(ingestion, second))[1])


async def test_only_a_changed_page_is_parsed_again(
    ingestion: Ingestion, parser: StubParser
) -> None:
    parser.contents = {1: "a", 2: "b", 3: "c", 4: "a"}
    await process(ingestion, await add_document(ingestion, pages=4))
    parser.parsed.clear()
    parser.contents[2] = "b, signed"
    changed = await add_document(ingestion, pages=4)
    await process(ingestion, changed)
    assert parser.parsed == [2]
    _, pages = await load(ingestion, changed)
    assert [page.reused for page in pages] == [True, False, True, True]


async def test_a_new_parser_version_parses_everything_again(
    ingestion: Ingestion, parser: StubParser
) -> None:
    await process(ingestion, await add_document(ingestion, sha256="2" * 64))
    parser.version = "2"
    parser.parsed.clear()
    await process(ingestion, await add_document(ingestion, sha256="2" * 64))
    assert parser.parsed == [1]


async def test_pages_whose_image_is_gone_are_parsed_instead_of_reused(
    ingestion: Ingestion, parser: StubParser
) -> None:
    first = await add_document(ingestion, sha256="3" * 64)
    await process(ingestion, first)
    await ingestion.storage.delete_folder(document_prefix(first))
    parser.parsed.clear()
    second = await add_document(ingestion, sha256="3" * 64)
    await process(ingestion, second)
    assert parser.parsed == [1]
    assert (await load(ingestion, second))[0].status is DocumentStatus.COMPLETED


async def search(ingestion: Ingestion, query: str, owner: str = "owner") -> list[tuple[str, int]]:
    passages = await search_passages(
        ingestion.sessions, ingestion.index, user_id=owner, query=query, limit=10
    )
    return [(passage.text, passage.page) for passage in passages]


async def test_a_processed_document_can_be_searched_by_its_owner(ingestion: Ingestion) -> None:
    await process(ingestion, await add_document(ingestion, pages=5))
    assert (await search(ingestion, "page 4"))[0] == ("page 4", 4)
    assert await search(ingestion, "page 4", owner="someone else") == []


async def test_repeated_text_is_embedded_once(ingestion: Ingestion, embedder: StubEmbedder) -> None:
    await process(ingestion, await add_document(ingestion, pages=3, owner="a"))
    assert sorted(embedder.embedded) == ["page 1", "page 2", "page 3"]
    embedder.embedded.clear()
    await process(ingestion, await add_document(ingestion, pages=4, owner="b"))
    assert embedder.embedded == ["page 4"]
    assert len(await search(ingestion, "page", owner="b")) == 4


async def test_pages_are_embedded_while_later_pages_are_parsed(
    ingestion: Ingestion, broker: RecordingBroker, embedder: StubEmbedder
) -> None:
    document_id = await add_document(ingestion, pages=5)
    await ingestion.process_document(document_id)
    first, *rest = broker.take_page_batches()
    await ingestion.parse_pages(document_id, first)
    await asyncio.gather(*ingestion.indexing_ahead)
    assert sorted(embedder.embedded) == ["page 1", "page 2"]
    assert await search(ingestion, "page 1") == []
    embedder.embedded.clear()

    for batch in rest:
        await ingestion.parse_pages(document_id, batch)
        await asyncio.gather(*ingestion.indexing_ahead)
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)
    assert sorted(embedder.embedded) == ["page 3", "page 4", "page 5"]
    found = await ingestion.index.search(
        user_id="owner", query="page", document_ids=None, kinds=None, limit=20
    )
    async with ingestion.sessions() as session:
        chunks = set(
            await session.scalars(select(Chunk.id).where(Chunk.document_id == document_id))
        )
    assert {passage.id for passage in found} == chunks


async def test_indexing_waits_while_the_embedding_service_is_down(
    ingestion: Ingestion, embedder: StubEmbedder, broker: RecordingBroker
) -> None:
    document_id = await add_document(ingestion, pages=2)
    embedder.is_down = True
    with pytest.raises(EmbeddingError):
        await process(ingestion, document_id)
    assert (await load(ingestion, document_id))[0].status is DocumentStatus.INDEXING

    embedder.is_down = False
    await make_stale(ingestion)
    await ingestion.release_stale_work()
    broker.jobs.clear()
    await ingestion.process_document(document_id)
    assert [job.task_name for job in broker.jobs] == [TaskName.INDEX_DOCUMENT]
    await ingestion.index_document(document_id)
    assert (await load(ingestion, document_id))[0].status is DocumentStatus.COMPLETED
    assert len(await search(ingestion, "page")) == 2


async def test_indexing_again_replaces_what_changed(
    ingestion: Ingestion, embedder: StubEmbedder
) -> None:
    document_id = await add_document(ingestion, pages=3)
    await process(ingestion, document_id)
    embedder.embedded.clear()
    async with ingestion.sessions.begin() as session:
        await session.execute(
            update(Element)
            .where(Element.document_id == document_id, Element.page_number == 2)
            .values(text="corrected")
        )
        await session.execute(update(Document).values(status=DocumentStatus.INDEXING))
    await ingestion.index_document(document_id)
    assert embedder.embedded == ["corrected"]
    found = await ingestion.index.search(
        user_id="owner", query="page", document_ids=None, kinds=None, limit=10
    )
    assert len(found) == 3
    assert sorted(await search(ingestion, "page")) == [
        ("corrected", 2),
        ("page 1", 1),
        ("page 3", 3),
    ]


async def test_deleting_a_document_while_it_is_indexed_leaves_nothing_behind(
    ingestion: Ingestion, embedder: StubEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = await add_document(ingestion, pages=5)
    embed = embedder.embed

    async def embed_and_delete(texts: list[str]) -> EmbeddingsResponse:
        async with ingestion.sessions.begin() as session:
            await session.execute(delete(Document).where(Document.id == document_id))
        return await embed(texts)

    # Nothing is embedded ahead, so every embedding belongs to the final indexing.
    async with ingestion.sessions.begin() as session:
        await session.execute(
            update(Document).where(Document.id == document_id).values(indexed_ahead=5)
        )
    monkeypatch.setattr(embedder, "embed", embed_and_delete)
    await process(ingestion, document_id)
    # Batches sent together finish, and nothing is sent after them.
    settings = ingestion.settings
    assert len(embedder.embedded) == settings.index_batch_size * settings.index_concurrency
    monkeypatch.undo()
    found = await ingestion.index.search(
        user_id="owner", query="page", document_ids=None, kinds=None, limit=10
    )
    assert found == []


async def test_a_slower_worker_keeps_what_a_faster_one_finished(
    ingestion: Ingestion, embedder: StubEmbedder, monkeypatch: pytest.MonkeyPatch
) -> None:
    document_id = await add_document(ingestion, pages=5)
    embed = embedder.embed

    async def embed_after_the_other_worker(texts: list[str]) -> EmbeddingsResponse:
        monkeypatch.undo()
        await ingestion.index_document(document_id)
        return await embed(texts)

    monkeypatch.setattr(embedder, "embed", embed_after_the_other_worker)
    await process(ingestion, document_id)
    document, pages = await load(ingestion, document_id)
    assert document.status is DocumentStatus.COMPLETED
    assert len(await search(ingestion, "page")) == 5
    for page in pages:
        assert b"".join([part async for part in ingestion.storage.stream(page.image_key)])


async def test_changing_the_embedding_model_fills_a_new_collection(
    ingestion: Ingestion, embedder: StubEmbedder
) -> None:
    await process(ingestion, await add_document(ingestion, pages=3))
    old, embedder.model = embedder.model, f"test-{uuid4().hex}"
    assert await search(ingestion, "page") == []
    embedder.embedded.clear()
    for _ in range(2):
        assert await ingestion.indexer.index_stored_chunks() == 1
    assert sorted(embedder.embedded) == ["page 1", "page 2", "page 3"]
    assert len(await search(ingestion, "page")) == 3
    embedder.model = old
    assert len(await search(ingestion, "page")) == 3


async def test_documents_cannot_pass_the_page_limit_together(ingestion: Ingestion) -> None:
    limited = replace(
        ingestion, settings=ingestion.settings.model_copy(update={"max_pages_per_user": 5})
    )
    documents = [await add_document(limited, pages=3) for _ in range(2)]
    await asyncio.gather(*(limited.process_document(item) for item in documents))
    loaded = [(await load(limited, item))[0] for item in documents]
    assert sorted(document.status for document in loaded) == sorted(
        [DocumentStatus.PARSING, DocumentStatus.FAILED]
    )
    (refused,) = [document for document in loaded if document.status is DocumentStatus.FAILED]
    assert refused.error_code == "page_limit_reached"
    assert refused.error_message and "3 pages" in refused.error_message


@dataclass
class StubVision:
    reads: bool = True

    def counter(self) -> TokenCounter:
        return TokenCounter(cast(SharedRateLimiter, StubLimiter()))

    async def read(
        self, image: bytes, elements: list[ElementContent], counter: TokenCounter
    ) -> list[ElementContent | None]:
        counter.calls += len(elements)
        counter.input_tokens += 1000 * len(elements)
        update = {"text": "a chart", "read_by_model": True, "approximate": True}
        return [element.model_copy(update=update) if self.reads else None for element in elements]


class StubLimiter:
    async def add_tokens(self, count: int) -> None:
        pass


@dataclass
class StubDetails:
    asked: int = 0

    def counter(self) -> TokenCounter:
        return TokenCounter(cast(SharedRateLimiter, StubLimiter()))

    async def read(
        self, pages: list[PageText], counter: TokenCounter
    ) -> tuple[list[Detail], list[Issue]]:
        self.asked += 1
        counter.calls += 1
        counter.output_tokens += 100
        return [Detail(name="title", value=pages[0].text, page=pages[0].number)], []


async def request_regions(ingestion: Ingestion, document_id: UUID) -> None:
    async with ingestion.sessions.begin() as session:
        await session.execute(
            update(Element)
            .where(Element.document_id == document_id, Element.model_reading.is_not(None))
            .values(model_reading=ModelReading.REQUESTED)
        )
        await session.execute(
            update(Document)
            .where(Document.id == document_id)
            .values(status=DocumentStatus.READING_REGIONS)
        )
    broker = cast(RecordingBroker, ingestion.broker)
    broker.jobs.clear()
    await ingestion.process_document(document_id)
    assert [job.task_name for job in broker.jobs] == [TaskName.READ_REGIONS]
    await ingestion.read_regions(document_id)
    await ingestion.build_tables(document_id)
    await ingestion.index_document(document_id)


async def issues_of(ingestion: Ingestion, document_id: UUID) -> dict[IssueKind, list[int]]:
    async with ingestion.sessions() as session:
        issues = await session.scalars(
            select(DocumentIssue).where(DocumentIssue.document_id == document_id)
        )
        return {issue.kind: issue.elements for issue in issues}


async def test_figures_are_offered_to_the_model_and_read_only_when_asked(
    ingestion: Ingestion, parser: StubParser
) -> None:
    vision, details = StubVision(), StubDetails()
    ingestion = replace(
        ingestion,
        vision=cast(VisionReader, vision),
        details=cast(DetailsReader, details),
    )
    parser.figures = {1}
    document_id = await add_document(ingestion, pages=2)
    await process(ingestion, document_id)

    async with ingestion.sessions() as session:
        figure = await session.scalar(
            select(Element).where(
                Element.document_id == document_id, Element.kind == ElementKind.FIGURE
            )
        )
        assert figure is not None
        assert (figure.read_by_model, figure.model_reading) == (False, ModelReading.SUGGESTED)
    assert (await issues_of(ingestion, document_id))[IssueKind.FIGURE_NOT_READ] == [figure.position]

    vision.reads = False
    await request_regions(ingestion, document_id)
    issues = await issues_of(ingestion, document_id)
    assert issues[IssueKind.MODEL_READING_FAILED] == [figure.position]

    vision.reads = True
    await request_regions(ingestion, document_id)
    document, _ = await load(ingestion, document_id)
    assert document.status is DocumentStatus.COMPLETED
    async with ingestion.sessions() as session:
        read = await session.get_one(Element, (document_id, 1, figure.position))
        assert (read.text, read.read_by_model, read.model_reading) == ("a chart", True, None)
        runs = await session.scalars(
            select(ModelUsage).where(ModelUsage.document_id == document_id)
        )
        used = sorted((run.purpose, run.calls) for run in runs)
    assert IssueKind.FIGURE_NOT_READ not in await issues_of(ingestion, document_id)
    # The details are read once, not again when tables are rebuilt after a reading.
    assert details.asked == 1
    assert used == [
        (ModelPurpose.DETAILS, 1),
        (ModelPurpose.REGIONS, 1),
        (ModelPurpose.REGIONS, 1),
    ]


async def test_model_readings_and_details_are_reused(
    ingestion: Ingestion, parser: StubParser
) -> None:
    ingestion = replace(
        ingestion,
        vision=cast(VisionReader, StubVision()),
        details=cast(DetailsReader, StubDetails()),
    )
    parser.figures = {1}
    first = await add_document(ingestion, pages=2, owner="a", sha256="2" * 64)
    await process(ingestion, first)
    await request_regions(ingestion, first)
    second = await add_document(ingestion, pages=2, owner="b", sha256="2" * 64)
    await process(ingestion, second)

    async with ingestion.sessions() as session:
        for document_id in (first, second):
            elements = await session.scalars(
                select(Element)
                .where(Element.document_id == document_id)
                .order_by(Element.page_number, Element.position)
            )
            assert [e.content.read_by_model for e in elements] == [False, True, False]
            details = await session.scalars(
                select(DocumentDetail).where(DocumentDetail.document_id == document_id)
            )
            assert [(d.name, d.value, d.page) for d in details] == [("title", "page 1", 1)]


async def test_users_take_turns_in_the_queue(ingestion: Ingestion, broker: RecordingBroker) -> None:
    ingestion = replace(
        ingestion, settings=ingestion.settings.model_copy(update={"max_queued_pages_per_user": 4})
    )
    large = await add_document(ingestion, pages=10, owner="a")
    await ingestion.process_document(large)
    assert broker.take_page_batches() == [[1, 2], [3, 4]]
    small = await add_document(ingestion, pages=2, owner="b")
    await ingestion.process_document(small)
    # The second user's pages wait behind two batches, not behind all ten pages.
    assert broker.take_page_batches() == [[1, 2]]

    await ingestion.parse_pages(large, [1, 2])
    assert broker.take_page_batches() == [[5, 6]]

    # A page waiting in the queue is not handed out again while its message may still come.
    await ingestion.release_stale_work()
    assert not broker.jobs
