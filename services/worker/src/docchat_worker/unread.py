import cv2
import numpy as np
from docchat_core.content import Region
from numpy.typing import NDArray
from PIL import Image

type Mask = NDArray[np.bool_]

_CONTRAST = 64
# Sizes are relative to the usual height of a line of text on the page.
_LONGEST_LETTER = 3
_TALLEST_LETTER = 1.2
_WORD_GAP = 0.6
_SMALLEST_MARK = 0.4
_MARGIN = 0.3


def find_unread_text(
    image: Image.Image, areas: list[Region], read: list[Region], pictures: list[Region]
) -> list[Region]:
    """Marks within the areas that look like text but that no recognised text covers."""
    heights = sorted(region.bottom - region.top for region in read)
    if not heights:
        return []
    height, width = image.height, image.width
    line = heights[len(heights) // 2] * height

    gray = np.asarray(image.convert("L")).astype(np.int16)
    background = cv2.medianBlur(gray.astype(np.uint8), 2 * round(line) + 1).astype(np.int16)
    ink: Mask = np.abs(gray - background) > _CONTRAST
    ink &= _mask(areas, width, height, 0)
    ink &= ~_mask(read, width, height, _MARGIN * line)
    ink &= ~_mask(pictures, width, height, 0)
    for size in ((round(line * _TALLEST_LETTER), 1), (1, round(line * _LONGEST_LETTER))):
        ruling = cv2.morphologyEx(ink.astype(np.uint8), cv2.MORPH_OPEN, np.ones(size, np.uint8))
        ink &= cv2.dilate(ruling, np.ones((3, 3), np.uint8)) == 0

    gap = max(1, round(line * _WORD_GAP))
    joined = cv2.dilate(ink.astype(np.uint8), np.ones((1, gap), np.uint8))
    _, _, found, _ = cv2.connectedComponentsWithStats(joined)
    return [
        Region(left=x / width, top=y / height, right=(x + w) / width, bottom=(y + h) / height)
        for x, y, w, h, _ in found[1:].tolist()
        # Taller than dust, no taller than two lines, and wider than a single stroke.
        if _SMALLEST_MARK * line <= h <= 2 * line and w >= (1 + _WORD_GAP) * line
    ]


def _mask(regions: list[Region], width: int, height: int, margin: float) -> Mask:
    mask = np.zeros((height, width), np.bool_)
    for region in regions:
        left, right = region.left * width - margin, region.right * width + margin
        top, bottom = region.top * height - margin, region.bottom * height + margin
        mask[max(0, round(top)) : round(bottom), max(0, round(left)) : round(right)] = True
    return mask
