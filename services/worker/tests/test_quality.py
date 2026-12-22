from typing import Any
from uuid import UUID

import pytest
from docchat_core.content import ElementKind, Region
from docchat_core.documents import Element, Page, PageMethod, PageStatus
from docchat_core.issues import IssueKind, Severity
from docchat_worker.quality import check_pages
from docchat_worker.settings import WorkerSettings

REGION = Region(left=0.1, top=0.1, right=0.9, bottom=0.2)


def page(**values: Any) -> Page:
    defaults = {
        "document_id": UUID(int=1),
        "number": 1,
        "status": PageStatus.PARSED,
        "method": PageMethod.OCR,
        "ocr_confidence": 0.97,
        "source_dpi": 200.0,
        "text_coverage": 0.99,
        "rotation": 0,
        "unread": [],
    }
    return Page(**{**defaults, **values})


def element(kind: ElementKind = ElementKind.TEXT) -> Element:
    return Element(
        kind=kind, text="", read_by_model=False, approximate=False, **REGION.model_dump()
    )


def found(page: Page, *elements: Element) -> list[tuple[IssueKind, Severity]]:
    issues = check_pages([page], {1: list(elements)}, WorkerSettings())
    assert all(issue.page == 1 for issue in issues)
    return [(issue.kind, issue.severity) for issue in issues]


def test_a_clean_page_has_no_issues() -> None:
    assert found(page(), element()) == []


@pytest.mark.parametrize(
    ("values", "kind", "severity"),
    [
        ({"ocr_confidence": 0.5}, IssueKind.LOW_OCR_CONFIDENCE, Severity.WARNING),
        ({"source_dpi": 72.0}, IssueKind.LOW_RESOLUTION, Severity.WARNING),
        ({"rotation": 180}, IssueKind.ROTATED_PAGE, Severity.WARNING),
        ({"text_coverage": 0.6}, IssueKind.TEXT_MISSING, Severity.ERROR),
        ({"unread": [REGION.model_dump()]}, IssueKind.UNREAD_TEXT, Severity.ERROR),
    ],
)
def test_a_doubtful_page_is_reported(
    values: dict[str, Any], kind: IssueKind, severity: Severity
) -> None:
    assert found(page(**values), element()) == [(kind, severity)]


def test_a_failed_page_is_reported_with_its_reason() -> None:
    failed = page(status=PageStatus.FAILED, method=None, error_message="It is damaged.")
    (issue,) = check_pages([failed], {}, WorkerSettings())
    assert (issue.kind, issue.message) == (IssueKind.PAGE_FAILED, "It is damaged.")


def test_only_a_page_that_is_not_blank_must_have_content() -> None:
    assert found(page()) == [(IssueKind.NO_CONTENT, Severity.ERROR)]
    assert found(page(method=PageMethod.BLANK, ocr_confidence=None)) == []


def test_a_figure_is_noted_as_not_read() -> None:
    assert found(page(), element(ElementKind.FIGURE)) == [
        (IssueKind.FIGURE_NOT_READ, Severity.INFO)
    ]
