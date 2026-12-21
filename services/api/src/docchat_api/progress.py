from collections.abc import AsyncIterator

from docchat_core.documents import FINAL_DOCUMENT_STATUSES, Document, PageStatus
from docchat_core.events import DocumentEvent, IngestionEvent, PageEvent

from docchat_api import documents
from docchat_api.resources import Resources


async def follow(
    resources: Resources, document: Document, last_event_id: str | None
) -> AsyncIterator[tuple[str, IngestionEvent]]:
    if last_event_id is None:
        # Read the position before the snapshot, so changes in between are sent again, not lost.
        last_event_id = await resources.events.latest_id(document.id)
        async for event in _snapshot(resources, document):
            yield last_event_id, event
            if _is_final(event):
                return

    block_ms = round(resources.settings.event_poll_seconds * 1000)
    while True:
        received = False
        async for event_id, event in resources.events.read(document.id, last_event_id, block_ms):
            received = True
            last_event_id = event_id
            yield event_id, event
            if _is_final(event):
                return
        if not received:
            current = await documents.get_document(
                resources, owner_id=document.owner_id, document_id=document.id
            )
            if current is None:
                return
            if current.status in FINAL_DOCUMENT_STATUSES:
                yield last_event_id, _document_event(current)
                return


async def _snapshot(resources: Resources, document: Document) -> AsyncIterator[IngestionEvent]:
    current = await documents.get_document(
        resources, owner_id=document.owner_id, document_id=document.id
    )
    if current is None:
        return
    for page in await documents.list_pages(resources, document.id):
        if page.status is not PageStatus.PENDING:
            yield PageEvent(
                number=page.number,
                status=page.status,
                method=page.method,
                error_code=page.error_code,
            )
    yield _document_event(current)


def _document_event(document: Document) -> DocumentEvent:
    return DocumentEvent(
        status=document.status, page_count=document.page_count, error_code=document.error_code
    )


def _is_final(event: IngestionEvent) -> bool:
    return isinstance(event, DocumentEvent) and event.status in FINAL_DOCUMENT_STATUSES
