import warnings
from pathlib import Path

import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_raw
from docchat_core.documents import MediaType
from PIL import Image, UnidentifiedImageError


class DocumentRejectedError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def count_pages(path: Path, media_type: MediaType) -> int | None:
    match media_type:
        case MediaType.PDF:
            return _count_pdf_pages(path)
        case MediaType.HTML:
            # HTML has no pages until it is rendered during parsing.
            return None
        case _:
            return _count_image_frames(path)


def _count_pdf_pages(path: Path) -> int:
    try:
        with pdfium.PdfDocument(path) as pdf:
            page_count = len(pdf)
    except pdfium.PdfiumError as error:
        if error.err_code == pdfium_raw.FPDF_ERR_PASSWORD:
            raise DocumentRejectedError(
                "password_protected", "The PDF is password-protected."
            ) from error
        raise DocumentRejectedError("corrupt_file", "The PDF could not be opened.") from error
    if page_count == 0:
        raise DocumentRejectedError("no_pages", "The PDF has no pages.")
    return page_count


def _count_image_frames(path: Path) -> int:
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(path) as image:
                frame_count: int = getattr(image, "n_frames", 1)
                for frame in range(frame_count):
                    image.seek(frame)
                    image.load()
                return frame_count
    except (Image.DecompressionBombWarning, Image.DecompressionBombError) as error:
        raise DocumentRejectedError(
            "image_too_large", "The image has too many pixels to process safely."
        ) from error
    except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as error:
        raise DocumentRejectedError("corrupt_file", "The image could not be opened.") from error
