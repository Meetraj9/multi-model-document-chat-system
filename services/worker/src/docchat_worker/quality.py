from collections.abc import Sequence

from docchat_core.content import ElementKind, Region
from docchat_core.documents import Element, Page, PageMethod, PageStatus
from docchat_core.issues import Issue, IssueKind, Severity

from docchat_worker.settings import WorkerSettings

_TEXT = frozenset({ElementKind.TEXT, ElementKind.HEADING, ElementKind.LIST_ITEM, ElementKind.TABLE})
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
    if not elements:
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
            kind=IssueKind.FIGURE_NOT_READ,
            severity=Severity.INFO,
            message="The contents of this figure were not read.",
            page=page.number,
            region=element.content.region,
        )
        for element in elements
        if element.kind is ElementKind.FIGURE and not element.content.read_by_model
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
