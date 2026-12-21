from docchat_core.documents import MediaType

SIGNATURE_BYTES = 1024

_IMAGE_SIGNATURES = {
    b"\x89PNG\r\n\x1a\n": MediaType.PNG,
    b"\xff\xd8\xff": MediaType.JPEG,
    b"II*\x00": MediaType.TIFF,
    b"MM\x00*": MediaType.TIFF,
}


def detect_media_type(head: bytes) -> MediaType | None:
    for signature, media_type in _IMAGE_SIGNATURES.items():
        if head.startswith(signature):
            return media_type
    # The PDF header may follow leading bytes, so readers search the start of the file.
    if b"%PDF-" in head[:SIGNATURE_BYTES]:
        return MediaType.PDF
    text = head[:SIGNATURE_BYTES].replace(b"\x00", b"").removeprefix(b"\xef\xbb\xbf").lower()
    if text.lstrip().startswith(b"<") and (b"<!doctype html" in text or b"<html" in text):
        return MediaType.HTML
    return None
