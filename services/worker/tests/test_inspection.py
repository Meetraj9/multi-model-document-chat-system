from pathlib import Path

import pypdfium2 as pdfium
import pytest
from docchat_core.documents import MediaType
from docchat_worker.inspection import DocumentRejectedError, count_pages
from PIL import Image

# RC4-encrypted PDF whose user password is not empty.
ENCRYPTED_PDF = b"""%%PDF-1.4
1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj
2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj
3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 72 72]>>endobj
4 0 obj<</Filter/Standard/V 1/R 2/P -4/O<%s>/U<%s>>>endobj
trailer<</Root 1 0 R/Encrypt 4 0 R/ID[<00><00>]/Size 5>>
%%%%EOF""" % (b"11" * 32, b"22" * 32)


def write_pdf(path: Path, pages: int) -> Path:
    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(200, 200)
    pdf.save(path)
    return path


def test_counts_pdf_pages(tmp_path: Path) -> None:
    assert count_pages(write_pdf(tmp_path / "a", 3), MediaType.PDF) == 3


def test_counts_every_tiff_frame(tmp_path: Path) -> None:
    frames = [Image.new("L", (10, 10)) for _ in range(2)]
    frames[0].save(tmp_path / "a", format="TIFF", save_all=True, append_images=frames[1:])
    assert count_pages(tmp_path / "a", MediaType.TIFF) == 2


def test_html_has_no_page_count_before_rendering(tmp_path: Path) -> None:
    assert count_pages(tmp_path / "a", MediaType.HTML) is None


def test_rejects_password_protected_pdf(tmp_path: Path) -> None:
    (tmp_path / "a").write_bytes(ENCRYPTED_PDF)
    with pytest.raises(DocumentRejectedError) as error:
        count_pages(tmp_path / "a", MediaType.PDF)
    assert error.value.code == "password_protected"


def test_rejects_corrupt_pdf(tmp_path: Path) -> None:
    (tmp_path / "a").write_bytes(b"%PDF-1.7\nnot a real file")
    with pytest.raises(DocumentRejectedError) as error:
        count_pages(tmp_path / "a", MediaType.PDF)
    assert error.value.code == "corrupt_file"


def test_rejects_truncated_image(tmp_path: Path) -> None:
    Image.effect_noise((200, 200), 50).save(tmp_path / "full.png")
    (tmp_path / "a").write_bytes((tmp_path / "full.png").read_bytes()[:5000])
    with pytest.raises(DocumentRejectedError) as error:
        count_pages(tmp_path / "a", MediaType.PNG)
    assert error.value.code == "corrupt_file"
