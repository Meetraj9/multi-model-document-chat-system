import asyncio
import json
import os
from collections.abc import AsyncIterator
from io import BytesIO
from itertools import pairwise
from typing import Any
from uuid import uuid4

import pypdfium2 as pdfium
import pytest
from docchat_api.main import create_app
from docchat_api.settings import ApiSettings
from docchat_core.database import SessionFactory
from httpx import ASGITransport, AsyncClient
from PIL import Image

from .conftest import database_url
from .identity import Identity

API_URL = os.environ.get("API_URL", "http://127.0.0.1:8000")
PATHS = (
    "",
    "/pages",
    "/pages/1",
    "/pages/1/image",
    "/tables",
    "/issues",
    "/events",
    "/regions",
    "/usage",
)
TERMINAL_STATUSES = {"completed", "completed_with_issues", "failed"}


@pytest.fixture
async def client(identity: Identity) -> AsyncIterator[AsyncClient]:
    user = await identity.new_user()
    async with AsyncClient(base_url=API_URL, headers=user.headers, timeout=30) as client:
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
    async with asyncio.timeout(60):
        while document["status"] not in TERMINAL_STATUSES:
            await asyncio.sleep(0.1)
            document = (await client.get(f"/documents/{document['id']}")).json()
    return document


@pytest.mark.parametrize(
    ("content", "filename", "media_type", "page_count"),
    [
        (pdf_bytes(3), "three pages.pdf", "application/pdf", 3),
        (png_bytes(), "picture.png", "image/png", 1),
        (b"<!doctype html><html><p>Hello</p></html>", "page.html", "text/html", 1),
        (pdf_bytes(1), "misleading.png", "application/pdf", 1),
    ],
)
async def test_supported_files_are_processed(
    client: AsyncClient, content: bytes, filename: str, media_type: str, page_count: int
) -> None:
    document = await upload_and_wait(client, content, filename)
    assert document["status"] == "completed"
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


async def test_users_cannot_see_each_others_documents(
    client: AsyncClient, identity: Identity
) -> None:
    document = await upload_and_wait(client, png_bytes(), "private.png")
    other = (await identity.new_user()).headers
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


async def read_events(
    client: AsyncClient, document_id: str, last_event_id: str | None = None
) -> list[tuple[str, str, dict[str, Any]]]:
    headers = {"Last-Event-ID": last_event_id} if last_event_id else {}
    events = []
    async with (
        asyncio.timeout(60),
        client.stream("GET", f"/documents/{document_id}/events", headers=headers) as response,
    ):
        assert response.status_code == 200
        event: dict[str, str] = {}
        async for line in response.aiter_lines():
            name, _, value = line.partition(": ")
            if name in ("id", "event", "data"):
                event[name] = value
            elif not line and "data" in event:
                events.append((event["id"], event["event"], json.loads(event["data"])))
                event = {}
    return events


async def test_page_content_and_image_can_be_read(client: AsyncClient) -> None:
    html = (
        b"<!doctype html><h1>Plan</h1><table><tr><th>Item</th><th>Mass</th></tr>"
        b"<tr><td><b>Pump</b></td><td>1.5</td></tr><tr><td>Valve</td><td>(2.5)</td></tr></table>"
    )
    url = f"/documents/{(await upload_and_wait(client, html, 'plan.html'))['id']}/pages"
    (summary,) = (await client.get(url)).json()
    assert (summary["status"], summary["method"]) == ("parsed", "html")

    elements = (await client.get(f"{url}/1")).json()["elements"]
    assert [element["kind"] for element in elements] == ["heading", "table"]
    assert [cell["text"] for cell in elements[1]["table"]["cells"]] == [
        "Item",
        "Mass",
        "Pump",
        "1.5",
        "Valve",
        "(2.5)",
    ]
    for element in elements:
        region = element["region"]
        assert 0 <= region["left"] < region["right"] <= 1
        assert 0 <= region["top"] < region["bottom"] <= 1

    tables = f"/documents/{url.split('/')[2]}/tables"
    (table,) = (await client.get(tables)).json()
    values = (await client.get(f"{tables}/{table['id']}")).json()["values"]
    assert [column["name"] for column in table["columns"]] == ["Item", "Mass"]
    assert [value["value"] for value in values if value["column"] == 1] == [1.5, -2.5]
    assert (await client.get(f"{tables}/{uuid4()}")).status_code == 404
    assert (await client.get(f"/documents/{url.split('/')[2]}/issues")).json() == []

    image = await client.get(f"{url}/1/image")
    assert image.headers["content-type"] == "image/webp"
    assert Image.open(BytesIO(image.content)).width > 0
    assert (await client.get(f"{url}/2")).status_code == 404


async def test_progress_can_be_followed_and_resumed(client: AsyncClient) -> None:
    body = {"file": ("a.html", b"<!doctype html><p>Hello</p>")}
    document_id = (await client.post("/documents", files=body)).json()["id"]
    events = await read_events(client, document_id)
    assert events[-1][1] == "document"
    assert events[-1][2]["status"] == "completed"

    replayed = await read_events(client, document_id, "0-1")
    ids = [tuple(map(int, event_id.split("-"))) for event_id, _, _ in replayed]
    assert all(earlier < later for earlier, later in pairwise(ids))
    middle = len(replayed) // 2
    resumed = await read_events(client, document_id, replayed[middle][0])
    assert resumed == replayed[middle + 1 :]
    assert (await read_events(client, document_id))[-1][2]["status"] == "completed"


async def test_a_finished_document_has_nothing_to_retry(client: AsyncClient) -> None:
    document = await upload_and_wait(client, pdf_bytes(1), "blank.pdf")
    response = await client.post(f"/documents/{document['id']}/retry")
    assert response.status_code == 409


async def test_a_document_without_doubtful_regions_offers_none_to_read(
    client: AsyncClient,
) -> None:
    url = f"/documents/{(await upload_and_wait(client, pdf_bytes(1), 'blank.pdf'))['id']}"
    offer = (await client.get(f"{url}/regions")).json()
    assert offer["regions"] == [] and offer["cost_per_region_usd"] > 0
    response = await client.post(f"{url}/regions", json={})
    assert (response.status_code, response.json()["detail"]["code"]) == (409, "nothing_to_read")
    assert (await client.get(f"{url}/usage")).json() == {"cost_usd": 0, "runs": []}


async def test_a_deleted_document_is_gone(client: AsyncClient) -> None:
    url = f"/documents/{(await upload_and_wait(client, pdf_bytes(1), 'a.pdf'))['id']}"
    assert (await client.delete(url)).status_code == 204
    for path in PATHS:
        assert (await client.get(url + path)).status_code == 404


async def test_other_users_cannot_reach_any_document_route(
    client: AsyncClient, identity: Identity
) -> None:
    url = f"/documents/{(await upload_and_wait(client, pdf_bytes(1), 'a.pdf'))['id']}"
    other = (await identity.new_user()).headers
    for path in PATHS:
        assert (await client.get(url + path, headers=other)).status_code == 404
    assert (await client.get(f"{url}/tables/{uuid4()}", headers=other)).status_code == 404
    assert (await client.post(f"{url}/retry", headers=other)).status_code == 404
    assert (await client.post(f"{url}/regions", json={}, headers=other)).status_code == 404
    assert (await client.delete(url, headers=other)).status_code == 404
    assert (await client.get(url)).status_code == 200


def html_bytes(*paragraphs: str) -> bytes:
    return f"<!doctype html><html>{''.join(f'<p>{p}</p>' for p in paragraphs)}</html>".encode()


async def test_a_question_finds_the_passage_that_answers_it(
    client: AsyncClient, identity: Identity
) -> None:
    pump = await upload_and_wait(
        client, html_bytes("The pump must be oiled every ninety days."), "pump.html"
    )
    await upload_and_wait(client, html_bytes("Lunch is served in the garden."), "lunch.html")
    query = {"query": "How often does the machine need lubrication?"}
    response = await client.post("/search", json=query)
    assert response.status_code == 200, response.text
    best = response.json()["passages"][0]
    assert (best["document_id"], best["page"]) == (pump["id"], 1)
    assert "ninety days" in best["text"]
    assert best["regions"]

    other = (await identity.new_user()).headers
    named = {**query, "document_ids": [pump["id"]]}
    for body in (query, named):
        assert (await client.post("/search", json=body, headers=other)).json() == {"passages": []}

    assert (await client.delete(f"/documents/{pump['id']}")).status_code == 204
    assert (await client.post("/search", json=named)).json() == {"passages": []}


@pytest.mark.parametrize("body", [{}, {"query": "  "}, {"query": "a", "limit": 0}])
async def test_an_invalid_search_is_refused(client: AsyncClient, body: dict[str, Any]) -> None:
    assert (await client.post("/search", json=body)).status_code == 422


async def test_search_needs_an_identity() -> None:
    async with AsyncClient(base_url=API_URL) as anonymous:
        assert (await anonymous.post("/search", json={"query": "a"})).status_code == 401


async def test_conversations_belong_to_their_user(client: AsyncClient, identity: Identity) -> None:
    created = await client.post("/conversations")
    assert created.status_code == 201
    path = f"/conversations/{created.json()['id']}"
    assert (await client.get("/conversations")).json() == {"items": [created.json()], "total": 1}
    assert (await client.get(f"{path}/messages")).json() == []

    other = (await identity.new_user()).headers
    question = {"question": "What is this?"}
    missing = await client.get(f"/conversations/{uuid4()}", headers=other)
    for response in (
        await client.get(path, headers=other),
        await client.get(f"{path}/messages", headers=other),
        await client.post(f"{path}/messages", json=question, headers=other),
        await client.delete(path, headers=other),
    ):
        assert (response.status_code, response.json()) == (404, missing.json())
    assert (await client.get("/conversations", headers=other)).json()["total"] == 0

    assert (await client.delete(path)).status_code == 204
    assert (await client.get(path)).status_code == 404


async def test_unusable_questions_are_refused(client: AsyncClient) -> None:
    path = f"/conversations/{(await client.post('/conversations')).json()['id']}/messages"
    for question in ("", "   ", "x" * 100_000):
        assert (await client.post(path, json={"question": question})).status_code == 422
    assert (await client.get(path)).json() == []


async def test_unknown_messages_are_not_found(client: AsyncClient) -> None:
    path = f"/conversations/{(await client.post('/conversations')).json()['id']}/messages/{uuid4()}"
    for response in (
        await client.get(path),
        await client.get(f"{path}/events"),
        await client.post(f"{path}/cancel"),
    ):
        assert response.status_code == 404
        assert response.json()["detail"]["code"] == "message_not_found"


async def test_a_question_needs_a_sign_in_that_outlasts_the_answer(
    client: AsyncClient, identity: Identity
) -> None:
    user = await identity.new_user(token_seconds=120)
    async with AsyncClient(base_url=API_URL, headers=user.headers, timeout=30) as short:
        path = f"/conversations/{(await short.post('/conversations')).json()['id']}/messages"
        response = await short.post(path, json={"question": "What is in my documents?"})
    assert response.status_code == 401
    assert response.json()["detail"]["code"] == "sign_in_expiring"


async def test_upload_is_refused_when_storage_is_unavailable(
    identity: Identity, sessions: SessionFactory
) -> None:
    user = await identity.new_user()
    app = create_app(
        ApiSettings(database_url=database_url(sessions), storage_url="http://127.0.0.1:9")
    )
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.post(
            "/documents", headers=user.headers, files={"file": ("a.pdf", pdf_bytes(1))}
        )
    assert response.status_code == 503
    assert response.json()["detail"]["code"] == "storage_unavailable"
