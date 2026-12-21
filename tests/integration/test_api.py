import asyncio
import os
from collections.abc import AsyncIterator
from io import BytesIO
from typing import Any
from uuid import uuid4

import pypdfium2 as pdfium
import pytest
from httpx import AsyncClient
from PIL import Image

API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000")
TERMINAL_STATUSES = {"inspected", "failed"}


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    async with AsyncClient(
        base_url=API_URL, headers={"X-User-Id": f"user-{uuid4()}"}, timeout=30
    ) as client:
        yield client


def pdf_bytes(pages: int) -> bytes:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(200, 200)
    body = BytesIO()
    pdf.save(body)
    return body.getvalue()


def png_bytes() -> bytes:
    body = BytesIO()
    Image.new("RGB", (20, 20)).save(body, format="PNG")
    return body.getvalue()


async def upload_and_wait(client: AsyncClient, content: bytes, filename: str) -> dict[str, Any]:
    response = await client.post("/documents", files={"file": (filename, content)})
    assert response.status_code == 202, response.text
    document: dict[str, Any] = response.json()
    async with asyncio.timeout(20):
        while document["status"] not in TERMINAL_STATUSES:
            await asyncio.sleep(0.1)
            document = (await client.get(f"/documents/{document['id']}")).json()
    return document


@pytest.mark.parametrize(
    ("content", "filename", "media_type", "page_count"),
    [
        (pdf_bytes(3), "three pages.pdf", "application/pdf", 3),
        (png_bytes(), "picture.png", "image/png", 1),
        (b"<!doctype html><html><p>Hello</p></html>", "page.html", "text/html", None),
        (pdf_bytes(1), "misleading.png", "application/pdf", 1),
    ],
)
async def test_supported_files_are_inspected(
    client: AsyncClient, content: bytes, filename: str, media_type: str, page_count: int | None
) -> None:
    document = await upload_and_wait(client, content, filename)
    assert document["status"] == "inspected"
    assert document["media_type"] == media_type
    assert document["page_count"] == page_count
    assert document["filename"] == filename


async def test_corrupt_file_fails_with_a_reason(client: AsyncClient) -> None:
    document = await upload_and_wait(client, b"%PDF-1.7 broken", "broken.pdf")
    assert (document["status"], document["error_code"]) == ("failed", "corrupt_file")


@pytest.mark.parametrize("content", [b"", b"MZ\x90\x00 program"])
async def test_unsupported_and_empty_files_are_refused(client: AsyncClient, content: bytes) -> None:
    response = await client.post("/documents", files={"file": ("report.pdf", content)})
    assert response.status_code == 415
    assert response.json()["detail"]["code"] == "unsupported_file_type"
    assert (await client.get("/documents")).json()["total"] == 0


async def test_oversized_file_is_refused(client: AsyncClient) -> None:
    content = b"%PDF-1.7" + bytes(51 * 1024 * 1024)
    response = await client.post("/documents", files={"file": ("large.pdf", content)})
    assert response.status_code == 413


async def test_users_cannot_see_each_others_documents(client: AsyncClient) -> None:
    document = await upload_and_wait(client, png_bytes(), "private.png")
    other = {"X-User-Id": f"user-{uuid4()}"}
    response = await client.get(f"/documents/{document['id']}", headers=other)
    missing = await client.get(f"/documents/{uuid4()}", headers=other)
    assert response.status_code == missing.status_code == 404
    assert response.json() == missing.json()
    assert (await client.get("/documents", headers=other)).json() == {"items": [], "total": 0}


async def test_requests_without_identity_are_refused() -> None:
    async with AsyncClient(base_url=API_URL) as anonymous:
        assert (await anonymous.get("/documents")).status_code == 401


async def test_documents_are_listed_newest_first_in_pages(client: AsyncClient) -> None:
    ids = [(await upload_and_wait(client, png_bytes(), f"{n}.png"))["id"] for n in range(3)]
    first = (await client.get("/documents", params={"limit": 2})).json()
    second = (await client.get("/documents", params={"limit": 2, "offset": 2})).json()
    assert first["total"] == 3
    assert [item["id"] for item in first["items"] + second["items"]] == ids[::-1]


async def test_all_dependencies_are_ready(client: AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.json() == {
        "ready": True,
        "checks": {"database": True, "queue": True, "storage": True},
    }
