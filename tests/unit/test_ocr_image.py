"""Ruled tables, coloured cells, pictures, bullets and bold print in page images."""

from __future__ import annotations

from typing import Any

import numpy as np
import pytest
from PIL import Image, ImageDraw

from pdfmd.conversion.ocr_image import (
    Grid,
    find_bullet,
    find_grids,
    find_pictures,
    has_fills,
    split_bullet,
    stroke_width,
)

DPI = 144  # two pixels per point


def drawing(width: int = 800, height: int = 600) -> tuple[Image.Image, ImageDraw.ImageDraw]:
    image = Image.new("L", (width, height), 255)
    return image, ImageDraw.Draw(image)


def grids(image: Image.Image) -> tuple[list[Grid], Any]:
    return find_grids(np.asarray(image), DPI)


def ruled(draw: ImageDraw.ImageDraw, xs: list[int], ys: list[int]) -> None:
    for y in ys:
        draw.line((xs[0], y, xs[-1], y), fill=0, width=2)
    for x in xs:
        draw.line((x, ys[0], x, ys[-1]), fill=0, width=2)


# ---- tables ----------------------------------------------------------------------


def test_ruled_table() -> None:
    image, draw = drawing()
    ruled(draw, [100, 300, 700], [100, 160, 220, 280])
    draw.text((120, 115), "Broms", fill=0)
    found, clean = grids(image)
    assert len(found) == 1
    assert found[0].box == pytest.approx((100, 100, 700, 280), abs=3)
    assert found[0].cells == [[0, 1], [2, 3], [4, 5]]
    # The lines are gone, the text is not.
    assert clean[150, 95:105].min() > 200 and clean[158:163, 500].min() > 200
    assert (clean[110:130, 115:160] < 100).any()


def test_merged_cells() -> None:
    image, draw = drawing()
    ruled(draw, [100, 300, 500, 700], [100, 160, 220, 280])
    draw.rectangle((304, 104, 696, 156), fill=255)  # columns 2 and 3 of the first row
    draw.rectangle((104, 164, 296, 276), fill=255)  # rows 2 and 3 of the first column
    (grid,), _ = grids(image)
    assert grid.cells == [[0, 1, 1], [3, 4, 5], [3, 7, 8]]
    assert grid.position(600, 130) == (0, 1) and grid.position(200, 250) == (1, 0)
    assert grid.position(10, 10) is None
    assert len(grid.boxes()) == 7
    assert grid.scaled(0.5, 10, 20).box == pytest.approx((60, 70, 360, 160), abs=3)


def test_coloured_cells_are_printed_as_dark_on_white() -> None:
    image, draw = drawing()
    ruled(draw, [100, 300, 700], [100, 160, 220])
    draw.rectangle((102, 102, 298, 158), fill=60)
    draw.rectangle((150, 120, 200, 135), fill=255)  # light "text"
    draw.rectangle((304, 164, 696, 216), fill=200)
    draw.rectangle((350, 180, 400, 195), fill=0)  # dark "text"
    _, clean = grids(image)
    assert clean[110, 110] > 240 and clean[125, 170] < 80
    assert clean[170, 600] > 240 and clean[185, 370] < 40


def test_table_that_continues_after_a_gap_is_joined() -> None:
    image, draw = drawing()
    ruled(draw, [100, 300, 700], [100, 160, 220])
    ruled(draw, [100, 300, 700], [230, 290, 350])
    (grid,), _ = grids(image)
    assert len(grid.cells) == 4 and grid.cells[2] == [4, 5]


def test_charts_and_frames_are_no_tables() -> None:
    image, draw = drawing()
    for box in ((300, 50, 500, 100), (100, 200, 300, 250), (500, 200, 700, 250)):
        draw.rectangle(box, outline=0, width=2)
    draw.line((400, 100, 400, 150), fill=0, width=2)
    draw.line((200, 150, 600, 150), fill=0, width=2)
    draw.line((200, 150, 200, 200), fill=0, width=2)
    draw.line((600, 150, 600, 200), fill=0, width=2)
    draw.rectangle((100, 400, 700, 500), outline=0, width=2)
    assert grids(image)[0] == []


def test_arrow_in_a_cell_is_no_row() -> None:
    image, draw = drawing()
    ruled(draw, [100, 300, 700], [100, 220, 340])
    draw.line((340, 160, 560, 160), fill=0, width=2)
    (grid,), _ = grids(image)
    assert len(grid.cells) == 2


# ---- pictures --------------------------------------------------------------------


def test_pictures_have_several_tones() -> None:
    image, draw = drawing()
    assert not has_fills(np.asarray(image), DPI)
    draw.rectangle((50, 50, 350, 200), fill=180)  # a coloured text box
    for i in range(300):
        draw.line((400 + i, 300, 400 + i, 500), fill=20 + i * 200 // 300)
    pixels = np.asarray(image)
    assert has_fills(pixels, DPI)
    ((x0, y0, x1, y1),) = find_pictures(pixels, DPI)
    assert (x0, y0, x1, y1) == pytest.approx((400, 300, 700, 500), abs=10)
    assert find_pictures(pixels, DPI, [Grid([390, 550, 710], [290, 510], [[0, 1]])]) == []


# ---- bullets and bold ------------------------------------------------------------


def test_find_bullet() -> None:
    image, draw = drawing(100, 60)
    draw.ellipse((20, 25, 28, 33), fill=0)
    assert find_bullet(np.asarray(image), (10, 15, 60, 45), 24) == pytest.approx((20, 29))
    draw.rectangle((40, 5, 44, 55), fill=0)  # something else in the area
    assert find_bullet(np.asarray(image), (10, 0, 60, 60), 24) is None
    image, draw = drawing(100, 60)
    draw.rectangle((20, 29, 38, 31), fill=0)
    assert find_bullet(np.asarray(image), (10, 15, 60, 45), 24) == pytest.approx((20, 39))
    assert find_bullet(np.asarray(image), (60, 15, 90, 45), 24) is None
    assert find_bullet(np.asarray(image), (0, 0, 2, 2), 24) is None


def test_split_bullet() -> None:
    image, draw = drawing(140, 60)
    draw.ellipse((20, 25, 28, 33), fill=0)
    draw.rectangle((40, 15, 44, 45), fill=0)
    draw.rectangle((50, 15, 54, 45), fill=0)
    pixels = np.asarray(image)
    assert split_bullet(pixels, (10, 10, 70, 50), 24) == pytest.approx((20, 29, 40))
    assert split_bullet(pixels, (36, 10, 47, 50), 24) is None
    assert split_bullet(pixels, (0, 0, 2, 2), 24) is None


def test_stroke_width() -> None:
    image, draw = drawing(100, 60)
    draw.rectangle((10, 10, 12, 50), fill=0)
    draw.rectangle((60, 10, 65, 50), fill=0)
    pixels = np.asarray(image)
    assert stroke_width(pixels, (5, 10, 40, 50)) == pytest.approx(3, abs=0.2)
    assert stroke_width(pixels, (45, 10, 90, 50)) == pytest.approx(6, abs=0.2)
    assert stroke_width(pixels, (30, 10, 40, 50)) == 0.0
    assert stroke_width(pixels, (0, 0, 2, 2)) == 0.0
