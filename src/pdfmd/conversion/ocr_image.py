"""What the picture of a scanned page shows besides its characters.

Tesseract returns words only. Ruled lines, round bullets and bold print are found
here in the greyscale image, so that tables, lists and emphasis can be rebuilt.
All functions take and return pixel coordinates.
"""

from __future__ import annotations

import itertools
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, NamedTuple

import numpy as np

Pixels = Any  # a two-dimensional numpy array


class Segment(NamedTuple):
    """A ruled line: its position across, and where it starts and ends."""

    at: float
    start: float
    end: float


@dataclass
class Grid:
    """A ruled table. ``cells`` holds the cell number of every row and column.

    Neighbouring positions with the same number are one merged cell.
    """

    xs: list[float]
    ys: list[float]
    cells: list[list[int]] = field(default_factory=list)

    @property
    def box(self) -> tuple[float, float, float, float]:
        return self.xs[0], self.ys[0], self.xs[-1], self.ys[-1]

    def scaled(self, scale: float, x0: float = 0.0, y0: float = 0.0) -> Grid:
        return Grid(
            [x * scale + x0 for x in self.xs], [y * scale + y0 for y in self.ys], self.cells
        )

    def position(self, x: float, y: float) -> tuple[int, int] | None:
        """``(row, column)`` of the merged cell at a point; its first position."""
        row = next((i for i in range(len(self.ys) - 1) if self.ys[i] <= y < self.ys[i + 1]), None)
        col = next((i for i in range(len(self.xs) - 1) if self.xs[i] <= x < self.xs[i + 1]), None)
        if row is None or col is None:
            return None
        number = self.cells[row][col]
        return next(
            (r, c)
            for r, numbers in enumerate(self.cells)
            for c, other in enumerate(numbers)
            if other == number
        )

    def boxes(self) -> list[tuple[float, float, float, float]]:
        """The rectangle of every merged cell."""
        found: dict[int, tuple[float, float, float, float]] = {}
        for r, numbers in enumerate(self.cells):
            for c, number in enumerate(numbers):
                x0, y0, x1, y1 = self.xs[c], self.ys[r], self.xs[c + 1], self.ys[r + 1]
                a, b, d, e = found.get(number, (x0, y0, x1, y1))
                found[number] = (min(a, x0), min(b, y0), max(d, x1), max(e, y1))
        return list(found.values())


# ---- ruled lines -----------------------------------------------------------------


def _shifted(pixels: Pixels, by: int) -> Pixels:
    """Rows moved down by ``by``, with the edge row repeated."""
    out = np.empty_like(pixels)
    if by > 0:
        out[by:], out[:by] = pixels[:-by], pixels[:1]
    else:
        out[:by], out[by:] = pixels[-by:], pixels[-1:]
    return out


def _rule_masks(pixels: Pixels, reach: int) -> tuple[Pixels, Pixels]:
    """Pixels on a dark horizontal line, and pixels on a line or an edge of a fill."""
    above, below = _shifted(pixels, reach), _shifted(pixels, -reach)
    ridge = (above - pixels > 20) & (below - pixels > 20)
    return ridge, ridge | (np.abs(above - below) > 25)


def _segments(mask: Pixels, shortest: int, gap: int) -> list[Segment]:
    """Horizontal runs in ``mask``, with the rows of one thick line combined."""
    found: list[list[float]] = []  # first row, last row, start, end
    for y in np.flatnonzero(mask.sum(axis=1) >= shortest * 0.8):
        x = np.flatnonzero(mask[y])
        cuts = np.flatnonzero(np.diff(x) > gap)
        starts = x[np.concatenate(([0], cuts + 1))]
        ends = x[np.concatenate((cuts, [len(x) - 1]))]
        for start, end in zip(starts, ends, strict=True):
            if end - start < shortest:
                continue
            for known in reversed(found[-60:]):
                shared = min(known[3], end) - max(known[2], start)
                if y - known[1] <= 2 and shared > 0.5 * min(known[3] - known[2], end - start):
                    known[1] = float(y)
                    known[2], known[3] = min(known[2], start), max(known[3], end)
                    break
            else:
                found.append([float(y), float(y), float(start), float(end)])
    return [Segment((a + b) / 2, c, d) for a, b, c, d in found]


def _clusters(values: Sequence[float], tolerance: float) -> list[float]:
    groups: list[list[float]] = []
    for value in sorted(values):
        if groups and value - groups[-1][-1] <= tolerance:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(g) / len(g) for g in groups]


def _covered(lines: Sequence[Segment], at: float, start: float, end: float, near: float) -> float:
    """The share of ``start``-``end`` that has a line at position ``at``."""
    spans = sorted((max(s.start, start), min(s.end, end)) for s in lines if abs(s.at - at) <= near)
    total, reached = 0.0, start
    for a, b in spans:
        total += max(0.0, b - max(a, reached))
        reached = max(reached, b)
    return total / max(1.0, end - start)


def _connected(rows: list[Segment], columns: list[Segment], near: float) -> list[tuple[Any, Any]]:
    """Groups of horizontal and vertical lines that touch each other."""
    group = list(range(len(rows) + len(columns)))

    def root(i: int) -> int:
        while group[i] != i:
            group[i] = group[group[i]]
            i = group[i]
        return i

    for i, h in enumerate(rows):
        for j, v in enumerate(columns):
            touches = h.start - near <= v.at <= h.end + near
            if touches and v.start - near <= h.at <= v.end + near:
                group[root(i)] = root(len(rows) + j)
    members: dict[int, tuple[list[Segment], list[Segment]]] = {}
    for i, line in enumerate([*rows, *columns]):
        members.setdefault(root(i), ([], []))[i >= len(rows)].append(line)
    return [m for m in members.values() if len(m[0]) >= 2 and m[1]]


def _grid(rows: Sequence[Segment], columns: Sequence[Segment], unit: float) -> Grid | None:
    """The table that a group of touching lines draws, if it is one.

    Lines of a chart also touch each other, but there no two lines run along
    the whole width.
    """
    near = 1.5 * unit
    x0, x1 = min(h.start for h in rows), max(h.end for h in rows)
    ys = _clusters([h.at for h in rows], 2 * unit)
    full = [y for y in ys if _covered(rows, y, x0, x1, near) >= 0.85]
    if len(full) < 2:
        return None
    ys = [y for y in ys if full[0] <= y <= full[-1]]
    # A line between columns is at least one row high; the stem of a letter is not.
    xs = [
        x
        for x in _clusters([v.at for v in columns], 2 * unit)
        if any(_covered(columns, x, a, b, near) >= 0.9 for a, b in itertools.pairwise(ys))
    ]
    inner = [x for x in xs if x0 + 4 * unit < x < x1 - 4 * unit]
    xs = [x0, *inner, x1]
    if len(xs) < 3 or len(xs) > 16 or x1 - x0 < 10 * unit * len(xs):
        return None

    n = len(xs) - 1

    def ruled(y: float) -> bool:
        """A line runs from column to column; an arrow starts beside a text."""
        shares = [(b - a, _covered(rows, y, a, b, near)) for a, b in itertools.pairwise(xs)]
        whole = sum(width for width, share in shares if share >= 0.85)
        return whole > 2 * sum(width for width, share in shares if 0.15 < share < 0.85)

    ys = [y for y in ys if y in (full[0], full[-1]) or ruled(y)]
    cells = [[r * n + c for c in range(n)] for r in range(len(ys) - 1)]

    def merge(keep: int, drop: int) -> None:
        for numbers in cells:
            numbers[:] = [keep if c == drop else c for c in numbers]

    for r in range(len(ys) - 1):
        for c in range(n):
            if c and _covered(columns, xs[c], ys[r], ys[r + 1], near) < 0.5:
                merge(cells[r][c - 1], cells[r][c])
            if r and _covered(rows, ys[r], xs[c], xs[c + 1], near) < 0.5:
                merge(cells[r - 1][c], cells[r][c])
    return Grid(xs, ys, cells)


def _joined(grids: Sequence[Grid], unit: float) -> list[Grid]:
    """Join tables that continue below a small gap with the same columns."""
    out: list[Grid] = []
    for grid in sorted(grids, key=lambda g: g.ys[0]):
        above = out[-1] if out else None
        if (
            above
            and 0 <= grid.ys[0] - above.ys[-1] <= 10 * unit
            and len(above.xs) == len(grid.xs)
            and all(abs(a - b) <= 2 * unit for a, b in zip(above.xs, grid.xs, strict=True))
        ):
            first = 1 + max(max(r) for r in above.cells)
            middle = (above.ys[-1] + grid.ys[0]) / 2
            above.ys = [*above.ys[:-1], middle, *grid.ys[1:]]
            above.cells += [[c + first for c in r] for r in grid.cells]
        else:
            out.append(grid)
    return [g for g in out if len(g.cells) >= 2]


def find_grids(pixels: Pixels, dpi: int) -> tuple[list[Grid], Pixels]:
    """Ruled tables on a page, and a copy of the page without ruled lines.

    Tesseract reads vertical lines as ``I`` or ``|`` and skips text between them.
    """
    unit = dpi / 72
    values = pixels.astype(np.int16)
    reach = max(2, round(1.2 * unit))
    ridge_h, line_h = _rule_masks(values, reach)
    ridge_v, line_v = _rule_masks(values.T, reach)
    gap = max(2, round(0.8 * unit))
    rows = _segments(line_h, round(24 * unit), gap)
    columns = _segments(line_v, round(8 * unit), gap)

    found = (_grid(*group, unit) for group in _connected(rows, columns, 1.5 * unit))
    grids = _joined([g for g in found if g], unit)

    clean = pixels.copy()
    # Only real lines are painted over; the edge of a fill or of dense text is no line.
    rules_h = _segments(ridge_h, round(24 * unit), 2)
    rules_v = _segments(ridge_v, round(24 * unit), 2)
    boxes = [box for g in grids for box in g.boxes()]
    for x0, y0, x1, y1 in boxes:
        rules_h += [Segment(y0, x0, x1), Segment(y1, x0, x1)]
        rules_v += [Segment(x0, y0, y1), Segment(x1, y0, y1)]
    for rules, ridge, target, source in (
        (rules_h, ridge_h, clean, values),
        (rules_v, ridge_v, clean.T, values.T),
    ):
        background = np.minimum(_shifted(source, reach + 1), _shifted(source, -reach - 1))
        for line in rules:
            band = slice(max(0, int(line.at - reach)), int(line.at + reach) + 1)
            span = slice(max(0, int(line.start - 2)), int(line.end + 3))
            on_line = ridge[band, span]
            target[band, span][on_line] = background[band, span][on_line]
    for x0, y0, x1, y1 in boxes:
        for y, x in itertools.product((y0, y1), (x0, x1)):  # what is left where lines cross
            corner = clean[
                max(0, int(y) - reach) : int(y) + reach + 1,
                max(0, int(x) - reach) : int(x) + reach + 1,
            ]
            corner[:] = np.percentile(corner, 90)
        _bleach(clean, (x0, y0, x1, y1), reach)
    return grids, clean


def _bleach(pixels: Pixels, box: tuple[float, float, float, float], margin: int) -> None:
    """Print a coloured cell as dark text on white.

    Light text on a dark colour would be lost, and the edge of a fill is read as a line.
    """
    left, top, right, bottom = (int(v) for v in box)
    cell = pixels[top + margin : bottom - margin, left + margin : right - margin]
    if not cell.size:
        return
    ground = max(1, int(np.median(cell)))
    if ground > 240:
        return
    light, dark = int((cell > ground + 50).sum()), int((cell < ground - 50).sum())
    if ground < 190 and light > 0.005 * cell.size and light > 3 * dark:
        cell[:] = 255 - cell
        ground = 255 - ground
    text = np.minimum(255, cell.astype(np.float32) * (255 / ground)).astype(np.uint8)
    pixels[top - 1 : bottom + 2, left - 1 : right + 2] = 255
    cell[:] = text


# ---- pictures --------------------------------------------------------------------


def has_fills(pixels: Pixels, dpi: int) -> bool:
    """Whether the page has coloured or dark areas at all."""
    return int(_filled(pixels, dpi)[0].sum()) >= 6


def _filled(pixels: Pixels, dpi: int) -> tuple[Pixels, int]:
    """Squares of about 4 points without paper in them, and their size in pixels."""
    size = max(4, round(4 * dpi / 72))
    height, width = pixels.shape[0] // size, pixels.shape[1] // size
    tiles = pixels[: height * size, : width * size].reshape(height, size, width, size)
    return (tiles < 246).mean(axis=(1, 3)) > 0.85, size


def find_pictures(
    pixels: Pixels, dpi: int, grids: Sequence[Grid] = ()
) -> list[tuple[int, int, int, int]]:
    """Photographs, maps and coloured drawings; not coloured boxes with text.

    A box has one ground colour, a picture has several. Coloured cells of the
    tables in ``grids`` are left out.
    """
    filled, size = _filled(pixels, dpi)
    smallest = 40 * dpi / 72
    found = []
    waiting = filled.copy()
    for start in zip(*np.nonzero(filled), strict=True):
        if not waiting[start]:
            continue
        waiting[start] = False
        area, stack = [], [start]
        while stack:
            y, x = stack.pop()
            area.append((y, x))
            for b, a in ((y + 1, x), (y - 1, x), (y, x + 1), (y, x - 1)):
                if 0 <= b < waiting.shape[0] and 0 <= a < waiting.shape[1] and waiting[b, a]:
                    waiting[b, a] = False
                    stack.append((b, a))
        top, left = (int(min(v)) * size for v in zip(*area, strict=True))
        bottom, right = (int(max(v) + 1) * size for v in zip(*area, strict=True))
        box = (bottom - top) * (right - left)
        if min(bottom - top, right - left) < smallest or len(area) * size**2 < 0.5 * box:
            continue
        middle = (left + right) / 2, (top + bottom) / 2
        if any(g.position(*middle) for g in grids):
            continue
        tones = np.bincount(pixels[top:bottom, left:right].ravel(), minlength=256)
        if np.convolve(tones, np.ones(17), "same").max() > 0.85 * box:
            continue
        found.append((left, top, right, bottom))
    return found


# ---- bullets and bold ------------------------------------------------------------


def _ink(region: Pixels) -> Pixels:
    return np.abs(region.astype(np.int16) - int(np.median(region))) > 60


def _is_bullet(ink: Pixels, size: float) -> tuple[int, int] | None:
    """Columns of a round bullet or dash when the region has nothing else."""
    rows, columns = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
    if not len(rows):
        return None
    x0, x1, y0, y1 = columns[0], columns[-1] + 1, rows[0], rows[-1] + 1
    width, height = (x1 - x0) / size, (y1 - y0) / size
    filled = ink[y0:y1, x0:x1].mean()
    middle = (y0 + y1) / 2 / ink.shape[0]
    dot = 0.1 <= width <= 0.55 and 0.1 <= height <= 0.55 and 0.6 <= width / height <= 1.6
    dash = 0.25 <= width <= 1.1 and height <= 0.16 and width > 2.5 * height
    if filled < 0.6 or not 0.25 <= middle <= 0.8 or not (dot or dash):
        return None
    return int(x0), int(x1)


def find_bullet(
    pixels: Pixels, box: tuple[float, float, float, float], size: float
) -> tuple[float, float] | None:
    """Left and right edge of the only mark in ``box``, if it is a bullet or dash."""
    x0, y0, x1, y1 = (max(0, round(v)) for v in box)
    region = pixels[y0:y1, x0:x1]
    if region.shape[0] < 4 or region.shape[1] < 4:
        return None
    found = _is_bullet(_ink(region), size)
    return (x0 + found[0], x0 + found[1]) if found else None


def split_bullet(
    pixels: Pixels, box: tuple[float, float, float, float], size: float
) -> tuple[float, float, float] | None:
    """The bullet at the start of a word it was joined to, and where the word starts."""
    x0, y0, x1, y1 = (max(0, round(v)) for v in box)
    region = pixels[y0:y1, x0:x1]
    if region.shape[0] < 4 or region.shape[1] < 4:
        return None
    ink = _ink(region)
    used = np.flatnonzero(ink.any(axis=0))
    cuts = np.flatnonzero(np.diff(used) > 0.12 * size)
    if not len(cuts):
        return None
    end, start = int(used[cuts[0]]) + 1, int(used[cuts[0] + 1])
    found = _is_bullet(ink[:, :end], size)
    return (x0 + found[0], x0 + found[1], x0 + start) if found else None


def stroke_width(pixels: Pixels, box: tuple[float, float, float, float]) -> float:
    """Typical width of the strokes in a word, relative to its height."""
    x0, y0, x1, y1 = (max(0, round(v)) for v in box)
    region = pixels[y0:y1, x0:x1]
    if region.shape[0] < 4 or region.shape[1] < 4:
        return 0.0
    ink = _ink(region)
    starts = (ink[:, 1:] & ~ink[:, :-1]).sum() + ink[:, 0].sum()
    return float(ink.sum() / starts) if starts else 0.0
