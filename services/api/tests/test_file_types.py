import pytest
from docchat_api.documents import clean_filename
from docchat_api.file_types import detect_media_type
from docchat_core.documents import MediaType


@pytest.mark.parametrize(
    ("head", "expected"),
    [
        (b"%PDF-1.7\n", MediaType.PDF),
        (b"\n\n%PDF-1.4", MediaType.PDF),
        (b"\x89PNG\r\n\x1a\n....", MediaType.PNG),
        (b"\xff\xd8\xff\xe0", MediaType.JPEG),
        (b"II*\x00", MediaType.TIFF),
        (b"\xef\xbb\xbf  <!DOCTYPE html><html>", MediaType.HTML),
        (b'<?xml version="1.0"?><html xmlns="x">', MediaType.HTML),
        ("<html>".encode("utf-16-le"), MediaType.HTML),
        (b"", None),
        (b"MZ\x90\x00", None),
        (b"plain text about <html> tags", None),
        (b"<svg></svg>", None),
    ],
)
def test_detects_type_from_content(head: bytes, expected: MediaType | None) -> None:
    assert detect_media_type(head) is expected


@pytest.mark.parametrize(
    ("filename", "expected"),
    [
        ("../../etc/report.pdf", "report.pdf"),
        ("a\x00b\n.pdf", "ab.pdf"),
        (None, "untitled"),
        ("x" * 300 + ".pdf", "x" * 251 + ".pdf"),
    ],
)
def test_cleans_filename(filename: str | None, expected: str) -> None:
    assert clean_filename(filename) == expected
