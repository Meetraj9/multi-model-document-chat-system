import asyncio
from uuid import uuid4

import pytest
from alembic import command
from docchat_core.database import create_engine, create_session_factory
from docchat_core.documents import Document, DocumentStatus, Page
from docchat_core.migrate import alembic_config
from pydantic import PostgresDsn
from sqlalchemy import func, select, text


async def test_documents_from_before_parsing_can_still_be_listed(
    empty_database: PostgresDsn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", str(empty_database))
    await asyncio.to_thread(command.upgrade, alembic_config(), "0001")
    engine = create_engine(empty_database)
    async with engine.begin() as connection:
        await connection.execute(
            text(
                "INSERT INTO documents (id, owner_id, filename, media_type, size_bytes, sha256,"
                " storage_key, status, attempts)"
                " VALUES (:id, 'owner', 'a.pdf', 'application/pdf', 1, '0', 'k', 'inspected', 1)"
            ),
            {"id": uuid4()},
        )
    await asyncio.to_thread(command.upgrade, alembic_config(), "head")
    async with create_session_factory(engine)() as session:
        document = (await session.scalars(select(Document))).one()
    assert (document.status, document.error_code) == (DocumentStatus.FAILED, "upload_again")
    await engine.dispose()


async def test_documents_parsed_before_tables_are_processed_again(
    empty_database: PostgresDsn, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DATABASE_URL", str(empty_database))
    await asyncio.to_thread(command.upgrade, alembic_config(), "0002")
    engine = create_engine(empty_database)
    async with engine.begin() as connection:
        for status in ("completed", "failed"):
            await connection.execute(
                text(
                    "INSERT INTO documents (id, owner_id, filename, media_type, size_bytes, sha256,"
                    " status, attempts, page_count)"
                    " VALUES (:id, 'owner', :status, 'application/pdf', 1, '0', :status,"
                    " 1, 1)"
                ),
                {"id": uuid4(), "status": status},
            )
        await connection.execute(
            text(
                "INSERT INTO pages (document_id, number, status, attempts)"
                " SELECT id, 1, 'parsed', 1 FROM documents"
            )
        )
    await asyncio.to_thread(command.upgrade, alembic_config(), "head")
    async with create_session_factory(engine)() as session:
        documents = {d.filename: d for d in await session.scalars(select(Document))}
        pages = await session.scalar(select(func.count()).select_from(Page))
    assert documents["completed"].status is DocumentStatus.UPLOADED
    assert documents["failed"].status is DocumentStatus.FAILED
    assert pages == 0
    await engine.dispose()
