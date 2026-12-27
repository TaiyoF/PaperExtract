"""Project PDF evidence into document blocks without re-parsing or rendering it."""

import html
import re
import warnings
from collections.abc import Iterator
from itertools import pairwise
from statistics import median

from ._spatial import guide_index
from .document import Document, Page
from .document_blocks import Block, Cell, Source
from .grid import _select_columns


def _bbox(box):
    return None if box is None else tuple(box)


def _axis(geometry):
    """Column direction in original PDF coordinates, including rotated pages."""
    row = max(geometry, key=lambda r: sum(b is not None for b in r), default=())
    boxes = [box for box in row if box is not None]
    if len(boxes) < 2:
        return 0, False
    first, last = boxes[0], boxes[-1]
    axis = 0 if abs(last[0] - first[0]) >= abs(last[1] - first[1]) else 1
    return axis, first[axis] > last[axis]


def _ruled_centers(geometry, width, axis, reverse):
    # Different rows may merge different columns. A single complete row is
    # unnecessary if their edges together still describe the full grid.
    edges = {box[k] for row in geometry for box in row if box for k in (axis, axis + 2)}
    if len(edges) != width + 1:
        return []
    return [(a + b) / 2 for a, b in pairwise(sorted(edges, reverse=reverse))]


def _guides(geometry, width, axis):
    """Infer anchors from rows with known slots, never from a shortened row."""
    anchors = [row for row in geometry if len(row) == width]
    guides, heights = [], []
    for group in zip(*anchors, strict=True):
        boxes = [box for box in group if box]
        if not boxes:
            return None
        left = [b[axis] for b in boxes]
        right = [b[axis + 2] for b in boxes]
        guides.append(
            (median(left), median((a + b) / 2 for a, b in zip(left, right, strict=True)), median(right))
        )
        heights.extend(b[3 - axis] - b[1 - axis] for b in boxes)
    return (guide_index(guides), median(heights)) if guides else None


def _plain_cell(value):
    """Remove presentation markup only from a Markdown table candidate."""
    value = re.sub(r"<br\s*/?>", "\n", value, flags=re.IGNORECASE)
    value = re.sub(r"</?(?:strong|em|b|i|u|sup|sub)>", "", value, flags=re.IGNORECASE)
    value = re.sub(r"(?<!\w)(\*\*|__|\*|_)(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", value)
    return html.unescape(value)


def _rows(page, index, table):
    geometry = table.get("cell_boxes") or []
    rows = table["rows"]
    method = table.get("method")
    width = table.get("column_count") or max(map(len, rows), default=0)
    axis, reverse = _axis(geometry)
    centers = _ruled_centers(geometry, width, axis, reverse) if method == "rules" else []
    sparse = method == "coordinates" and any(len(r) < width for r in rows)
    guides = _guides(geometry, width, axis) if sparse else None
    for number, row in enumerate(rows, 1):
        boxes = geometry[number - 1] if number <= len(geometry) else ()
        where = {"page": page, "table": index, "row": number}
        cells = []
        slots = None
        if sparse and 0 < len(row) < width:
            if guides and len(boxes) == len(row) and all(boxes):
                lookup, em = guides
                spans = [(box[axis], box[axis + 2]) for box in boxes]
                slots = _select_columns(lookup.nearest(spans), em)
            if slots is None:
                warnings.warn(
                    f"Page {page}, table {index}, row {number}: uncertain columns; using row-local positions",
                    stacklevel=3,
                )
        j = 0
        while j < len(row):
            box = _bbox(boxes[j]) if j < len(boxes) else None
            if method == "rules" and row[j] is None and box is None:
                # A cell spanning several rows can cover this position from above.
                j += 1
                continue
            end = j + 1
            # Only a covered column of a ruled cell may be absorbed. A printed
            # blank, even with no text box, still occupies its original column.
            while (
                box
                and end < len(row)
                and end < len(centers)
                and row[end] is None
                and end < len(boxes)
                and boxes[end] is None
                and box[axis] < centers[end] < box[axis + 2]
            ):
                end += 1
            value = row[j] or ""
            if method == "markdown":
                value = _plain_cell(value)
            column = slots[j] if slots is not None else j
            cells.append(Cell(value, column + 1, span=end - j, source=Source(**where, bbox=box)))
            j = end
        # The table area and individual cell boxes are measured. A raw row
        # quotation cannot be inferred from the strings assigned to its cells.
        yield Block("row", "", cells=tuple(cells), source=Source(**where, bbox=_bbox(table.get("bbox"))))


def iter_blocks(source: Page | Document) -> Iterator[Block]:
    """Yield the body, table rows and candidate regions of each physical page.

    Keep one body block even for an empty page. Reflow may join or reorder
    paragraphs, so only the page has a reliable complete raw-text counterpart.
    A candidate's raw_text=None means no literal source text is available.
    """
    if isinstance(source, Page):
        pages = (source,)
    elif isinstance(source, Document):
        pages = source.pages
    else:
        raise TypeError("expected a Page or Document")

    for page in pages:
        number = page.number
        yield Block("paragraph", page.text, source=Source(page=number), raw_text=page.raw_text)
        for index, table in enumerate(page.tables, 1):
            yield from _rows(number, index, table)
        for formula in page.formulas:
            yield Block(
                "formula",
                formula.get("tex") or "",
                source=Source(page=number, bbox=_bbox(formula["bbox"])),
            )
        for figure in page.figures or ():
            yield Block(
                "figure",
                figure.get("caption") or "",
                source=Source(page=number, bbox=_bbox(figure["bbox"])),
            )
