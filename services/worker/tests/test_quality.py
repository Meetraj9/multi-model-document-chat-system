from typing import Any
from uuid import UUID

import pytest
from docchat_core.content import ElementKind, Region
from docchat_core.documents import Element, ModelReading, Page, PageMethod, PageStatus
from docchat_core.issues import Issue, IssueKind, Severity
from docchat_worker.quality import check_pages, link_to_elements, model_readings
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
        "missing_pictures": [],
    }
    return Page(**{**defaults, **values})


def element(kind: ElementKind = ElementKind.TEXT, position: int = 0, **values: Any) -> Element:
    defaults = {"text": "", "read_by_model": False, "approximate": False, "table": None}
    return Element(
        kind=kind, page_number=1, position=position, **{**defaults, **values}, **REGION.model_dump()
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


def test_a_picture_from_another_website_is_reported_but_not_offered_to_the_model() -> None:
    html = page(method=PageMethod.HTML, missing_pictures=[REGION.model_dump()])
    (issue,) = check_pages([html], {1: [element()]}, WorkerSettings())
    assert (issue.kind, issue.elements) == (IssueKind.PICTURE_NOT_LOADED, [])
    # A page that shows only such pictures is not reported as unreadable.
    assert [issue.kind for issue in check_pages([html], {}, WorkerSettings())] == [
        IssueKind.PICTURE_NOT_LOADED
    ]


def test_issues_the_model_could_resolve_name_the_elements_it_would_read() -> None:
    text = element(ElementKind.TEXT, 0)
    table = element(ElementKind.TABLE, 1, table={"row_count": 0, "column_count": 0, "cells": []})
    figure = element(ElementKind.FIGURE, 2)
    done = element(ElementKind.TEXT, 3, read_by_model=True)
    elements = {1: [text, table, figure, done]}
    cell = Region(left=0.4, top=0.12, right=0.5, bottom=0.18)
    issues = link_to_elements(
        [
            *check_pages([page(ocr_confidence=0.5)], elements, WorkerSettings()),
            Issue(
                kind=IssueKind.MISSING_LABEL,
                severity=Severity.WARNING,
                message="",
                page=1,
                region=cell,
            ),
            Issue(kind=IssueKind.ROTATED_PAGE, severity=Severity.WARNING, message="", page=1),
        ],
        elements,
    )
    linked = {issue.kind: issue.elements for issue in issues}
    assert linked == {
        IssueKind.LOW_OCR_CONFIDENCE: [0, 1],
        IssueKind.FIGURE_NOT_READ: [2],
        IssueKind.MISSING_LABEL: [1],
        IssueKind.ROTATED_PAGE: [],
        IssueKind.READ_BY_MODEL: [],
    }
    readings = model_readings(issues, elements)
    assert readings == {
        (1, 0): ModelReading.SUGGESTED,
        (1, 1): ModelReading.SUGGESTED,
        (1, 2): ModelReading.SUGGESTED,
        (1, 3): None,
    }


def test_a_failed_reading_is_reported_and_can_be_asked_for_again() -> None:
    figure = element(ElementKind.FIGURE, 0, model_reading=ModelReading.FAILED)
    issues = link_to_elements(check_pages([page()], {1: [figure]}, WorkerSettings()), {1: [figure]})
    assert {issue.kind: issue.elements for issue in issues} == {
        IssueKind.FIGURE_NOT_READ: [0],
        IssueKind.MODEL_READING_FAILED: [0],
    }
    assert model_readings(issues, {1: [figure]}) == {(1, 0): ModelReading.FAILED}
