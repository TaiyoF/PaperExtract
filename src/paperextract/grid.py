"""Read one table at a time, including tables turned relative to the rest of a page.

All boxes returned to callers stay in PDF space. The temporary axes (u, v)
are only used to recognize rows and columns within a single table.
"""

import itertools
import math
import re
from collections import Counter
from dataclasses import dataclass, replace
from statistics import median

import pymupdf as pdf

from ._spatial import PythonGuideIndex, guide_distance, guide_index
from .reading import COMPOUND


def unwrap_label(text):
    """Only resolve a discretionary hyphen at an explicit word wrap."""

    def replacement(match):
        word = match[1] + "-" + match[2]
        return word if COMPOUND.search(word) else match[1] + match[2]

    text = re.sub(r"\u00ad(?:\s*<br\s*/?>\s*|\s*\n\s*)?", "", text)
    return re.sub(r"([A-Za-z]{2,})-(?:\s*<br\s*/?>\s*|\s*\n\s*)([a-z]{2,})", replacement, text)


@dataclass
class Piece:
    text: str
    box: pdf.Rect
    left: float
    right: float
    baseline: float
    size: float
    spans: tuple = ()

    @property
    def center(self):
        return (self.left + self.right) / 2

    def append(self, other):
        return replace(
            self,
            text=unwrap_label(self.text.rstrip() + "\n" + other.text.lstrip()),
            box=self.box | other.box,
            left=min(self.left, other.left),
            right=max(self.right, other.right),
            spans=(),
        )


def _project(spans, rect, transform, display):
    if not spans:
        return None
    value = display({"spans": spans})
    if not value:
        return None
    normal = [s for s in spans if s["text"].strip() and not (s.get("flags", 0) & pdf.TEXT_FONT_SUPERSCRIPT)]
    main = max(normal or spans, key=lambda s: len(s["text"].strip()))
    flat = rect * transform
    return Piece(
        value, rect, flat.x0, flat.x1, (pdf.Point(main["origin"]) * transform).y, main["size"], tuple(spans)
    )


def _lines_in_area(lines, bbox, display):
    area = pdf.Rect(bbox)
    weights = Counter()
    selected = []
    for line in lines:
        box = pdf.Rect(line["bbox"])
        if not box.get_area() or (box & area).get_area() < 0.5 * box.get_area():
            continue
        dx, dy = line.get("dir", (1, 0))
        direction = round(dx), round(dy)
        if sum(map(abs, direction)) != 1:
            continue
        weights[direction] += len(display(line))
        selected.append((direction, line, box))
    if not weights:
        return [], (1, 0), pdf.Matrix(1, 1)
    (a, b), weight = weights.most_common(1)[0]
    # Use a quarter turn only when supported by most of the actual text.
    if weight < sum(weights.values()) * 0.7:
        a, b = 1, 0
    transform = pdf.Matrix(a, -b, b, a, 0, 0)
    items = []
    for direction, line, box in selected:
        if direction == (a, b) and (piece := _project(line["spans"], box, transform, display)):
            items.append(piece)
    return items, (a, b), transform


def _physical_lines(items, em):
    result = []
    for item in sorted(items, key=lambda p: (p.baseline, p.left)):
        if not result or item.baseline - result[-1][0].baseline > em * 0.38:
            result.append([])
        result[-1].append(item)
    return [sorted(row, key=lambda p: p.left) for row in result]


def _columns(rows, em):
    """Infer guides from repeated complete lines; leave irregular layouts unforced."""
    left = min(r[0].left for r in rows)
    anchors = [r for r in rows if len(r) >= 3 and r[0].left - left < 2 * em and len(r[0].text.strip()) > 1]
    if len(anchors) < 2:
        return []
    counts = Counter(map(len, anchors))
    for width in sorted((n for n, count in counts.items() if count >= 2), reverse=True):
        group = [r for r in anchors if len(r) == width]
        guides = [
            (median(p.left for p in cells), median(p.center for p in cells), median(p.right for p in cells))
            for cells in zip(*group, strict=True)
        ]
        if all(
            min(_distance(p, g) for p in col) < em
            for g, col in zip(guides, zip(*group, strict=True), strict=True)
        ):
            support = sum(
                sum(_distance(p, g) < em * 1.15 for p, g in zip(r, guides, strict=True)) >= 0.8 * width
                for r in group
            )
            if support >= 2:
                return guides
    return []


def _distance(p, g):
    return guide_distance(p.left, p.center, p.right, g)


def _numeric_columns(rows, em, transform, display):
    """A wide numerical table may have *no* fully separated example row.

    Split only independent decimal numbers that begin at repeated positions.
    The minus sign is part of the following value. Intervals, parentheses,
    footnotes and embedded prose are not candidates.
    """
    decimal = r"[−–+-]?\s*(?:\d*\.\d+)%?"
    multi = re.compile(rf"{decimal}(?:\s+{decimal})+")
    points = Counter()
    for row in rows:
        starts = set()
        for cell in row[1:]:
            for span in cell.spans:
                if re.fullmatch(decimal, span["text"].strip()):
                    starts.add(round((pdf.Rect(span["bbox"]) * transform).x0))
        points.update(starts)
    # A column centered at a half point can round to either adjacent integer.
    guides = [(x, x, x) for x, n in points.items() if n + points[x - 1] + points[x + 1] >= 3]
    if len(guides) < 6:
        return rows
    expanded = []
    for row in rows:
        pieces = []
        for cell in row:
            if multi.fullmatch(cell.text):
                candidates = _split(cell, guides, transform, display, em)
                if all(re.fullmatch(decimal, p.text) for p in candidates):
                    pieces.extend(candidates)
                    continue
            pieces.append(cell)
        expanded.append(pieces)
    return expanded


def _attach_exponents(row, em, transform, display):
    """A superscript after a subscript can start its own PDF line/cell."""
    result = []
    for item in row:
        if result and len(item.spans) > 1:
            last = result[-1]
            first = item.spans[0]
            height = (pdf.Point(first["origin"]) * transform).y
            if (
                last.spans
                and last.text[-1:].isalpha()
                and abs(last.right - item.left) < 0.25 * em
                and first["size"] < 0.86 * em
                and height < last.baseline - 0.2 * em
                and re.fullmatch(r"[+\-−]?\d+", first["text"])
                and item.spans[1]["text"].lstrip().startswith(("=", "<", ">"))
            ):
                raised = {**first, "flags": first.get("flags", 0) | pdf.TEXT_FONT_SUPERSCRIPT}
                spans = (*last.spans, raised, *item.spans[1:])
                result[-1] = _project(spans, last.box | item.box, transform, display)
                continue
        result.append(item)
    return result


def _split(piece, guides, transform, display, em):
    # A PDF line can contain the end of one column and the start of the next.
    # A neighboring column has to start at a repeated guide, after an actual gap.
    if len(piece.spans) < 2 or not guides:
        return [piece]
    starts = [g[0] for g in guides if piece.left + 1.7 * em < g[0] < piece.right - em * 0.3]
    if not starts:
        return [piece]
    chunks = [[]]
    prior = None
    for span in piece.spans:
        if not span["text"].strip():
            if chunks[-1]:
                chunks[-1].append(span)
            continue
        flat = pdf.Rect(span["bbox"]) * transform
        if (
            prior
            and flat.x0 - prior.x1 >= 0.4 * em
            and any(abs(flat.x0 - x) < 0.25 * em for x in starts)
            and not (span.get("flags", 0) & pdf.TEXT_FONT_SUPERSCRIPT)
        ):
            chunks.append([])
        chunks[-1].append(span)
        prior = flat
    if len(chunks) == 1:
        return [piece]
    result = []
    for group in chunks:
        box = pdf.Rect()
        for span in group:
            if span["text"].strip():
                box |= pdf.Rect(span["bbox"])
        if item := _project(group, box, transform, display):
            result.append(item)
    return result


def _select_columns(candidates, em):
    """Apply sparse-row tolerance, ordering, and ambiguity rules to nearest guides."""
    slots = []
    last = -1
    for candidate in candidates:
        if candidate is None:
            return None
        col, distance, second = candidate
        if (
            distance > 1.55 * em
            or col <= last
            or (second is not None and second - distance < em * 0.12 and distance > em * 0.3)
        ):
            return None
        slots.append(col)
        last = col
    return slots


def _assign(row, guides, em, columns=None):
    """Map a sparse row without shifting later values across empty cells."""
    spans = [(item.left, item.right) for item in row]
    index = columns if columns is not None else PythonGuideIndex(guides)
    slots = _select_columns(index.nearest(spans), em)
    return None if slots is None else dict(zip(slots, row, strict=True))


def _fold_rows(lines, guides, em, transform, display):
    if not guides:
        return lines
    columns = guide_index(guides)
    data = []
    for line in lines:
        if len(line) < len(guides):
            split = [v for p in line for v in _split(p, guides, transform, display, em)]
            if len(split) > len(line):
                aligned = _assign(split, guides, em, columns)
                if aligned is not None:
                    data.append((split, aligned))
                    continue
        aligned = _assign(line, guides, em, columns)
        data.append((line, aligned))

    # A full-width row with category labels can be followed by the corresponding
    # numeric line. Require a repeated paired layout before merging numeric data.
    def paired(i):
        prev, cols = data[i - 1]
        line, after = data[i]
        return (
            cols
            and after
            and 0 in cols
            and 0 not in after
            and len(after) >= 2
            and after.keys() == cols.keys() - {0}
            and all(re.search(r"\d", v.text) for v in line)
            and line[0].baseline - prev[0].baseline <= 1.32 * em
        )

    pair_lines = {i for i in range(1, len(data)) if paired(i)}
    # Long prose tables have many incomplete physical lines per logical row.
    # Require repeated full-width starts and repeated multi-line continuations.
    starts = [
        i for i, (line, cols) in enumerate(data) if cols and 0 in cols and len(cols) >= 0.8 * len(guides)
    ]
    tall = (
        len(guides) >= 4
        and len(starts) >= 3
        and sum(j - i >= 3 for i, j in itertools.pairwise(starts)) >= len(starts) / 2
        and sum(len(item[0]) for item in data) >= 4 * len(starts)
    )
    result = []
    for i, (line, aligned) in enumerate(data):
        if result and aligned:
            _raw, cols, baseline = result[-1]
            if (
                cols
                and len(cols) == 1
                and 0 in cols
                and 0 in aligned
                and len(aligned) >= 3
                and 0 < line[0].baseline - baseline < 1.85 * em
                and abs(aligned[0].left - cols[0].left) < 0.5 * em
                and (cols[0].text.count("(") > cols[0].text.count(")") or cols[0].text.endswith("-"))
                and aligned[0].text[:1].islower()
            ):
                merged = aligned.copy()
                merged[0] = cols[0].append(aligned[0])
                result[-1] = ([merged[j] for j in sorted(merged)], merged, line[0].baseline)
                continue
            # A wrapped stub can be set in a larger typeface than the values.
            wrap_limit = 1.85 if len(line) == 1 and line[0].text[:1].islower() else 1.35
            if len(line) == 1 and re.fullmatch(r"\(\d+\s+(?:to|through)\s+\d+\)", line[0].text):
                wrap_limit = 1.55
            close = 0 < line[0].baseline - baseline <= wrap_limit * em
            if (
                close
                and cols
                and len(cols) >= 3
                and len(aligned) < len(cols)
                and aligned.keys() <= cols.keys()
            ):
                label = aligned.get(0)
                is_text = not all(re.match(r"^[\s(]*[+\-−–]?[.0-9]", p.text) for p in line)
                if label and re.fullmatch(r"\(\d+\s+(?:to|through)\s+\d+\)", label.text):
                    is_text = True
                # A parenthesized measurement can start the next physical line
                # of a prose cell. Require words and a stable interior indent.
                if (
                    not label
                    and len(aligned) == 1
                    and len(guides) >= 4
                    and re.match(r"^\(\d", line[0].text)
                    and re.search(r"\b[a-z]{3,}\b", line[0].text, re.IGNORECASE)
                ):
                    is_text = True
                continuation = not label or (label.text[:1].islower() or label.text.startswith("("))
                same_left = all(abs(p.left - cols[j].left) < em * 0.7 for j, p in aligned.items())
                wrapped_block = (
                    tall
                    and i not in starts
                    and same_left
                    and len(aligned) <= 0.65 * len(guides)
                    and any(not re.fullmatch(r"[\s0-9.,+%\-–−]*", p.text) for p in line)
                )
                if (
                    wrapped_block
                    or (is_text and continuation and same_left)
                    or (i in pair_lines and len(pair_lines) >= 2)
                ):
                    merged = cols.copy()
                    for j, item in aligned.items():
                        merged[j] = cols[j].append(item)
                    result[-1] = ([merged[j] for j in sorted(merged)], merged, line[0].baseline)
                    continue
        result.append((line, aligned, line[0].baseline))
    rows = []
    for line, aligned, _ in result:
        if aligned and len(aligned) >= 2 and len(aligned) < len(guides):
            rows.append([aligned.get(i) for i in range(len(guides))])
        else:
            rows.append(line)
    return rows


def _irregular_guides(rows, em, transform):
    """Triangular matrices can have a different number of values on every line.
    Look for independently repeated starts after physical gaps in PDF spans.
    """
    starts = Counter()
    for row in rows:
        points = set()
        for cell in row:
            points.add(round(cell.left * 2) / 2)
            prior = None
            for span in cell.spans:
                if not span["text"].strip():
                    continue
                box = pdf.Rect(span["bbox"]) * transform
                if prior and box.x0 - prior.x1 >= 0.4 * em:
                    points.add(round(box.x0 * 2) / 2)
                prior = box
        starts.update(points)
    stable = sorted(v for v, count in starts.items() if count >= 3)
    if len(stable) >= 3 and all(b - a > 1.5 * em for a, b in itertools.pairwise(stable)):
        return [(x, x, x) for x in stable]
    return []


def _triangle(rows, em, transform, display):
    """Use consecutive, centered indices to split a tightly packed correlation matrix."""
    if len(rows) < 5:
        return rows
    head = rows[0]
    if len(head) < 4 or [p.text for p in head[1:]] != [str(n) for n in range(1, len(head))]:
        return rows
    seen = 0
    result = []
    for row in rows:
        number = re.match(r"^\((\d+)\)\s*\S", row[0].text)
        if not number or not 1 < int(number[1]) <= len(head) or len(row) < 2:
            result.append(row)
            continue
        parts = [row[0]]
        for item in row[1:]:
            starts = [(item.left, item.left, item.left)]
            for span in item.spans:
                if re.match(r"^[+−–—.-]?\d", span["text"].strip()):
                    x = (pdf.Rect(span["bbox"]) * transform).x0
                    starts.append((x, x, x))
            parts.extend(_split(item, starts, transform, display, em))
        if len(parts) == int(number[1]) and all(
            abs(part.center - header.center) < em * 1.2 and re.fullmatch(r"[+−–—-]?\d*\.\d+[*†‡]*", part.text)
            for part, header in zip(parts[1:], head[1:])
        ):
            seen += 1
            result.append(parts)
        else:
            result.append(row)
    return result if seen >= 3 else rows


def build_grid(lines, bbox, display):
    items, direction, transform = _lines_in_area(lines, bbox, display)
    if not items:
        return None
    em = median(p.size for p in items)
    physical = _physical_lines(items, em)
    physical = [_attach_exponents(row, em, transform, display) for row in physical]
    physical = _numeric_columns(physical, em, transform, display)
    physical = _triangle(physical, em, transform, display)
    guides = _columns(physical, em)
    if not guides and len(physical) >= 5 and len({len(row) for row in physical}) >= 4:
        starts = _irregular_guides(physical, em, transform)
        if starts:
            physical = [
                [part for cell in row for part in _split(cell, starts, transform, display, em)]
                for row in physical
            ]
            guides = _columns(physical, em)
    folded = _fold_rows(physical, guides, em, transform, display)
    return {
        "method": "coordinates",
        "bbox": list(bbox),
        "rows": [[p.text if p else "" for p in row] for row in folded],
        "cell_boxes": [[list(p.box) if p else None for p in row] for row in folded],
        "orientation": round(math.degrees(math.atan2(-direction[1], direction[0]))) % 360,
        "column_count": len(guides),
    }
