import asyncio
import hashlib
import logging
from pathlib import PurePath
from typing import BinaryIO
from uuid import UUID, uuid4

from docchat_core.documents import Document, MediaType
from docchat_core.queue import TaskName, enqueue_document_task
from sqlalchemy import func, select
from taskiq.exceptions import SendTaskError

from docchat_api.resources import Resources

logger = logging.getLogger(__name__)

MAX_FILENAME_LENGTH = 255
HASH_CHUNK_BYTES = 1024 * 1024


def clean_filename(filename: str | None) -> str:
    name = PurePath(filename or "").name
    printable = "".join(character for character in name if character.isprintable())
    return printable[-MAX_FILENAME_LENGTH:] or "untitled"


def hash_file(body: BinaryIO) -> str:
    digest = hashlib.sha256()
    while chunk := body.read(HASH_CHUNK_BYTES):
        digest.update(chunk)
    return digest.hexdigest()


async def create_document(
    resources: Resources,
    *,
    owner_id: str,
    filename: str | None,
    media_type: MediaType,
    size_bytes: int,
    body: BinaryIO,
) -> Document:
    sha256 = await asyncio.to_thread(hash_file, body)
    document_id = uuid4()
    document = Document(
        id=document_id,
        owner_id=owner_id,
        filename=clean_filename(filename),
        media_type=media_type,
        size_bytes=size_bytes,
        sha256=sha256,
        storage_key=f"originals/{document_id}",
    )
    await resources.storage.upload(document.storage_key, body, media_type)
    async with resources.sessions.begin() as session:
        session.add(document)

    try:
        await enqueue_document_task(resources.broker, TaskName.INSPECT_DOCUMENT, document_id)
    except SendTaskError:
        # The worker's sweep queues stored documents that never got a job.
        logger.exception("Could not queue document %s", document_id)
    return document


async def list_documents(
    resources: Resources, *, owner_id: str, limit: int, offset: int
) -> tuple[list[Document], int]:
    owned = Document.owner_id == owner_id
    async with resources.sessions() as session:
        total = await session.scalar(select(func.count()).select_from(Document).where(owned))
        documents = await session.scalars(
            select(Document)
            .where(owned)
            .order_by(Document.created_at.desc(), Document.id)
            .limit(limit)
            .offset(offset)
        )
        return list(documents), total or 0


async def get_document(
    resources: Resources, *, owner_id: str, document_id: UUID
) -> Document | None:
    async with resources.sessions() as session:
        document: Document | None = await session.scalar(
            select(Document).where(Document.id == document_id, Document.owner_id == owner_id)
        )
        return document
