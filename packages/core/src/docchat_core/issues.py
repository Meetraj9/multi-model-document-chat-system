from enum import StrEnum

from pydantic import BaseModel

from docchat_core.content import Region


class IssueKind(StrEnum):
    PAGE_FAILED = "page_failed"
    NO_CONTENT = "no_content"
    TEXT_MISSING = "text_missing"
    UNREAD_TEXT = "unread_text"
    LOW_OCR_CONFIDENCE = "low_ocr_confidence"
    LOW_RESOLUTION = "low_resolution"
    ROTATED_PAGE = "rotated_page"
    TURNED_PAGE = "turned_page"
    EMPTY_TABLE = "empty_table"
    SIDEWAYS_TABLE = "sideways_table"
    MERGED_CELLS = "merged_cells"
    MISSING_LABEL = "missing_label"
    VALUES_IN_HEADER = "values_in_header"
    MIXED_COLUMN = "mixed_column"
    AMBIGUOUS_NUMBERS = "ambiguous_numbers"
    UNCERTAIN_JOIN = "uncertain_join"
    FIGURE_NOT_READ = "figure_not_read"
    PICTURE_NOT_LOADED = "picture_not_loaded"
    MODEL_READING_FAILED = "model_reading_failed"
    READ_BY_MODEL = "read_by_model"
    DETAILS_NOT_READ = "details_not_read"


class Severity(StrEnum):
    # Content is missing.
    ERROR = "error"
    # Content is stored but may be wrong.
    WARNING = "warning"
    # Content is known not to be covered yet.
    INFO = "info"


class Issue(BaseModel):
    kind: IssueKind
    severity: Severity
    message: str
    page: int | None = None
    region: Region | None = None
    # Positions of the elements on the page that the model could read to resolve it.
    elements: list[int] = []
