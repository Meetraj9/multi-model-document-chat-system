from collections.abc import Sequence

from docchat_core.content import ElementKind, Region
from docchat_core.documents import Element, ModelReading, Page, PageMethod, PageStatus
from docchat_core.issues import Issue, IssueKind, Severity

from docchat_worker.settings import WorkerSettings

_TEXT = frozenset({ElementKind.TEXT, ElementKind.HEADING, ElementKind.LIST_ITEM, ElementKind.TABLE})
_READ_AGAIN = frozenset(
    {ElementKind.TEXT, ElementKind.HEADING, ElementKind.LIST_ITEM, ElementKind.CAPTION}
)
# What the table checks report when the parser's reading of a table is probably wrong.
_DOUBTFUL_TABLE = frozenset(
    {IssueKind.VALUES_IN_HEADER, IssueKind.MISSING_LABEL, IssueKind.MERGED_CELLS}
)
_MODEL_READ = {
    False: "This was read from the page image by a model, so it may contain reading errors.",
    True: "This chart was read by a model, so its values are estimates.",
}


def check_pages(
    pages: Sequence[Page], elements: dict[int, list[Element]], settings: WorkerSettings
) -> list[Issue]:
    return [
        issue
        for page in pages
        for issue in _check_page(page, elements.get(page.number, []), settings)
    ]


def _check_page(page: Page, elements: list[Element], settings: WorkerSettings) -> list[Issue]:
    def issue(kind: IssueKind, severity: Severity, message: str) -> Issue:
        return Issue(kind=kind, severity=severity, message=message, page=page.number)

    if page.status is PageStatus.FAILED:
        message = page.error_message or "This page could not be read."
        return [issue(IssueKind.PAGE_FAILED, Severity.ERROR, message)]
    if page.method is PageMethod.BLANK:
        return []

    issues = []
    if not elements and not page.missing_pictures:
        message = "This page is not blank, but nothing could be read from it."
        issues.append(issue(IssueKind.NO_CONTENT, Severity.ERROR, message))
    elif page.text_coverage is not None and page.text_coverage < settings.min_text_coverage:
        message = f"About {1 - page.text_coverage:.0%} of the words on this page were not kept."
        issues.append(issue(IssueKind.TEXT_MISSING, Severity.ERROR, message))
    issues += [
        Issue(
            kind=IssueKind.UNREAD_TEXT,
            severity=Severity.ERROR,
            message="Something here looks like text but was not recognised.",
            page=page.number,
            region=Region.model_validate(region),
        )
        for region in page.unread
    ]
    texts = [element for element in elements if element.kind in _TEXT]
    reread = bool(texts) and all(element.content.read_by_model for element in texts)
    poorly_read = (
        page.ocr_confidence is not None and page.ocr_confidence < settings.min_ocr_confidence
    )
    if poorly_read and not reread:
        message = f"Text recognition was only {page.ocr_confidence:.0%} confident on this page."
        issues.append(issue(IssueKind.LOW_OCR_CONFIDENCE, Severity.WARNING, message))
    if page.source_dpi is not None and page.source_dpi < settings.min_scan_dpi:
        message = (
            "The image of this page has a low resolution, so tables and small text may be wrong."
        )
        issues.append(issue(IssueKind.LOW_RESOLUTION, Severity.WARNING, message))
    if page.rotation:
        message = "This page is turned, so the order of its text and its tables may be wrong."
        issues.append(issue(IssueKind.ROTATED_PAGE, Severity.WARNING, message))
    if page.turned:
        message = f"This page was turned by {page.turned} degrees to read it upright."
        issues.append(issue(IssueKind.TURNED_PAGE, Severity.INFO, message))
    issues += [
        Issue(
            kind=IssueKind.PICTURE_NOT_LOADED,
            severity=Severity.INFO,
            message="This picture is on another website, which is not loaded, so it was not read.",
            page=page.number,
            region=Region.model_validate(region),
        )
        for region in page.missing_pictures
    ]
    issues += [
        Issue(
            kind=IssueKind.FIGURE_NOT_READ,
            severity=Severity.INFO,
            message="The contents of this figure were not read.",
            page=page.number,
            region=element.content.region,
            elements=[element.position],
        )
        for element in elements
        if element.kind is ElementKind.FIGURE and not element.content.read_by_model
    ]
    issues += [
        Issue(
            kind=IssueKind.MODEL_READING_FAILED,
            severity=Severity.WARNING,
            message="The model could not read this. You can ask it to try again.",
            page=page.number,
            region=element.content.region,
            elements=[element.position],
        )
        for element in elements
        if element.model_reading is ModelReading.FAILED
    ]
    issues += [
        Issue(
            kind=IssueKind.READ_BY_MODEL,
            severity=Severity.INFO,
            message=_MODEL_READ[element.content.approximate],
            page=page.number,
            region=element.content.region,
        )
        for element in elements
        if element.content.read_by_model
    ]
    return issues


def link_to_elements(issues: Sequence[Issue], elements: dict[int, list[Element]]) -> list[Issue]:
    """Names, on each issue the model could resolve, the elements it would read from the image."""
    linked = []
    for issue in issues:
        found = [
            element.position
            for element in elements.get(issue.page or 0, [])
            if not element.read_by_model and _resolves(issue, element)
        ]
        merged = sorted({*issue.elements, *found})
        linked.append(issue.model_copy(update={"elements": merged}))
    return linked


def model_readings(
    issues: Sequence[Issue], elements: dict[int, list[Element]]
) -> dict[tuple[int, int], ModelReading | None]:
    """What each element should be marked with: read by the model on request, or not needed."""
    wanted = {(issue.page, position) for issue in issues for position in issue.elements}
    return {
        (number, element.position): (
            None
            if element.read_by_model or (number, element.position) not in wanted
            else ModelReading.FAILED
            if element.model_reading is ModelReading.FAILED
            else ModelReading.SUGGESTED
        )
        for number, page_elements in elements.items()
        for element in page_elements
    }


def _resolves(issue: Issue, element: Element) -> bool:
    if issue.kind is IssueKind.LOW_OCR_CONFIDENCE:
        return element.kind in _READ_AGAIN or element.table is not None
    if issue.kind in _DOUBTFUL_TABLE and element.table is not None and issue.region:
        centre_x = (issue.region.left + issue.region.right) / 2
        centre_y = (issue.region.top + issue.region.bottom) / 2
        return (
            element.left <= centre_x <= element.right and element.top <= centre_y <= element.bottom
        )
    return False
