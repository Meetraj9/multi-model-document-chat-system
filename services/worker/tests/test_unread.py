import pytest
from docchat_core.content import Region
from docchat_worker.unread import find_unread_text
from PIL import Image, ImageDraw, ImageFont

WIDTH, HEIGHT = 800, 400
PAGE = [Region(left=0, top=0, right=1, bottom=1)]


def region(box: tuple[float, float, float, float]) -> Region:
    left, top, right, bottom = box
    return Region(left=left / WIDTH, top=top / HEIGHT, right=right / WIDTH, bottom=bottom / HEIGHT)


@pytest.fixture
def table() -> tuple[Image.Image, list[Region]]:
    """A ruled table of four words, with the place of each word."""
    image = Image.new("RGB", (WIDTH, HEIGHT), "#f4ecd8")
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(24)
    for x in (100, 400, 700):
        draw.line((x, 100, x, 220), fill="black", width=3)
    for y in (100, 160, 220):
        draw.line((100, y, 700, y), fill="black", width=3)
    words = []
    for word, position in (
        ("Pump", (120, 115)),
        ("17.25", (420, 115)),
        ("Valve", (120, 175)),
        ("Gpd2", (420, 175)),
    ):
        draw.text(position, word, fill="black", font=font)
        words.append(region(draw.textbbox(position, word, font=font)))
    return image, words


def test_text_that_was_not_recognised_is_found(table: tuple[Image.Image, list[Region]]) -> None:
    image, words = table
    (found,) = find_unread_text(image, PAGE, words[:3], [])
    missed = words[3]
    assert found.left < missed.right and found.right > missed.left
    assert found.top < missed.bottom and found.bottom > missed.top


def test_rulings_and_recognised_text_are_not_reported(
    table: tuple[Image.Image, list[Region]],
) -> None:
    image, words = table
    assert find_unread_text(image, PAGE, words, []) == []


def test_pictures_are_left_out(table: tuple[Image.Image, list[Region]]) -> None:
    image, words = table
    assert find_unread_text(image, PAGE, words[:3], [region((410, 165, 690, 215))]) == []
