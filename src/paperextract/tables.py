"""Compare table candidates with the native text, never with a stored answer key."""

import re
import unicodedata
from collections import Counter, defaultdict
from html import unescape

import pymupdf as pdf

from .grid import build_grid, unwrap_label

CAPTION = re.compile(r"(?im)^\s*(?:tab\.|table|表)\s*[a-z]?\s*\d+")
_DASHES = str.maketrans("−–—‐‑﹣", "------")


_EXPONENTS = str.maketrans("0123456789+-−()", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁽⁾")


def repeated_columns(blocks):
    """Find uncaptioned continuations using repeated rows of separate PDF lines."""
    anchors = Counter()
    for block in blocks:
        values = [s.strip() for s in block["text"].splitlines() if s.strip()]
        if (
            len(values) < 3
            or len(values) > 24
            or len(values[0]) > 65
            or not any(c.isalpha() for c in values[0])
            or block["margin"]
        ):
            continue
        if sum(
            bool(re.fullmatch(r"[<>≤≥]?\s*[−–+-]?(?:\d+(?:[.,]\d+)?|\.\d+)\s*[%*∗]*", s)) for s in values[1:]
        ) < max(2, 0.65 * (len(values) - 1)):
            continue
        x, _, right, _ = block["bbox"]
        if right - x >= 80:
            anchors[round(x / 6), len(values)] += 1
    return max(anchors.values(), default=0) >= 3


def _display_line(line):
    # Preserve explicit superscripts only. A normal minus may denote subtraction.
    return "".join(
        span["text"].translate(_EXPONENTS)
        if span.get("flags", 0) & pdf.TEXT_FONT_SUPERSCRIPT
        else span["text"]
        for span in line["spans"]
    ).strip()


def _md_value(value):
    return re.sub(
        r"<sup>([0-9+\-−()]+)</sup>",
        lambda match: match[1].translate(_EXPONENTS),
        unwrap_label(value.strip().replace(r"\|", "|")),
        flags=re.IGNORECASE,
    )


def _key(value):
    # Ignore markup for comparison. The output retains superscript digits and signs.
    s = re.sub(
        r"</?(?:sup|sub|u|mark|b|i|strong|em|span|a|s|small|br)\b[^>]*>",
        "",
        value or "",
        flags=re.IGNORECASE,
    )
    s = unicodedata.normalize("NFKC", unescape(s)).casefold().translate(_DASHES)
    return "".join(c for c in s if c.isalnum() or c in ".+-%=<>±≤≥,()[]:")


def _supported(row, source):
    values = [_key(value) for value in row]
    return bool(
        len(values) >= 3
        and all(values)
        and sum(c.isalpha() for c in values[0]) >= 2
        and sum(any(c.isdigit() for c in v) for v in values[1:]) >= 2
        and len("".join(values)) >= 10
        and "".join(values) in source
    )


def _coordinate_table(lines, bbox):
    return build_grid(lines, bbox, _display_line)


def _markdown_table(s, bbox):
    rows = []
    for line in s.splitlines():
        line = line.strip()
        if line.startswith("|") and line.endswith("|") and not re.fullmatch(r"[|:\s-]+", line):
            rows.append([_md_value(v) for v in re.split(r"(?<!\\)\|", line[1:-1])])
    if rows:
        return {"method": "markdown", "bbox": list(bbox), "rows": rows}
    return None


def _ruled_tables(page, lines):
    # Match the text first. Keep source order within a key, since several
    # different raised strings can normalize to the same printed value.
    raised = {}
    for line in lines:
        if any(span["flags"] & pdf.TEXT_FONT_SUPERSCRIPT for span in line["spans"]):
            display = _display_line(line)
            box = pdf.Rect(line["bbox"])
            raised.setdefault(_key(display), []).append((box, display))
    result = []
    for table in page.find_tables(strategy="lines").tables:
        rows = [[unwrap_label(cell) if cell else cell for cell in row] for row in table.extract()]
        if not rows:
            continue
        # find_tables returns plain text. Use a raised span only when the
        # position and the complete cell text agree, not a number in another cell.
        for cells, geometry in zip(rows, table.rows, strict=False):
            for i, (value, rect) in enumerate(zip(cells, geometry.cells, strict=False)):
                if not raised or not rect or not value:
                    continue
                for box, display in raised.get(_key(value), ()):
                    # Skip disjoint boxes but keep MuPDF's half-area test,
                    # including its coordinate rounding near the threshold.
                    if rect[2] <= box.x0 or rect[0] >= box.x1 or rect[3] <= box.y0 or rect[1] >= box.y1:
                        continue
                    if (pdf.Rect(rect) & box).get_area() > box.get_area() * 0.5:
                        cells[i] = display
                        break
        geometry = [[list(cell) if cell else None for cell in r.cells] for r in table.rows]
        # Some rule detectors return both edges of a 2 pt stroke as columns.
        # Never collapse a normal-width blank or an empty spanning cell.
        if len(geometry) == len(rows) and all(len(r) == len(rows[0]) for r in [*rows, *geometry]):
            strokes = [
                j
                for j in range(len(rows[0]))
                if all(
                    not row[j] and cells[j] and 0 < cells[j][2] - cells[j][0] <= 2.5
                    for row, cells in zip(rows, geometry, strict=True)
                )
            ]
            if strokes and len(strokes) < len(rows[0]):
                for collection in (rows, geometry):
                    for row in collection:
                        for j in reversed(strokes):
                            del row[j]
        result.append(
            {
                "method": "rules",
                "bbox": list(table.bbox),
                "rows": rows,
                "cell_boxes": geometry,
            }
        )
    return result


def _shape(row):
    return (
        len(row) >= 3
        and all(row)
        and sum(c.isalpha() for c in _key(row[0])) >= 2
        and sum(any(c.isdigit() for c in _key(v)) for v in row[1:]) >= 2
    )


def _assess(table, native):
    table["supported_rows"] = [i for i, row in enumerate(table["rows"]) if _supported(row, native)]
    table["irregular"] = len({len(row) for row in table["rows"]}) > 1
    width = table.get("column_count", 0)
    # Geometry can recover non-contiguous wrapped lines and sideways tables.
    # Do not call a reconstructed line a literal quotation.
    table["aligned_rows"] = [
        i
        for i, row in enumerate(table["rows"])
        if width
        and len(row) == width
        and _shape(row)
        and all(_key(c) in native for c in row if "\n" not in c)
    ]
    return len(set(table["supported_rows"]) | set(table["aligned_rows"]))


def _annotate(table):
    rows = table["rows"]
    hist = Counter(len(r) for r in rows if len(r) >= 2)
    width = table.get("column_count") or (hist.most_common(1)[0][0] if hist else 0)
    table["column_count"] = width
    ruled = table.get("method") == "rules"
    # A label is a candidate only. Keep group headings and individual column
    # labels separately, without filling genuinely missing numeric cells.
    header_count = 0
    for index, row in enumerate(rows):
        values = [_key(v) for v in row[1:] if v]
        if ruled and index and row[0] and not values and any(rows[index - 1][1:]):
            # A category label below the column headings starts the body.
            break
        numbered_tiers = (
            index + 1 < len(rows)
            and len(row) == width
            and len(values) >= 2
            and all(re.fullmatch(r"\d+[a-zぁ-ヿ一-鿿]+|[a-zぁ-ヿ一-鿿]+(?:\([a-z]+\))?", v) for v in values)
            and len(rows[index + 1]) == width
            and all(rows[index + 1][1:])
            and len(set(rows[index + 1][1:])) < len(rows[index + 1][1:])
        )
        if not numbered_tiers and any(
            re.match(r"^[+−–<>=±]*[.0-9-]", v) and not re.match(r"^\d+%[a-z]", v) for v in values
        ):
            break
        if header_count >= 4:
            break
        header_count += 1
    if header_count == len(rows):
        header_count = 0
    table["header_rows"] = list(range(header_count))
    headings = [[] for _ in range(width)]
    for i in range(header_count):
        row = rows[i]
        if len(row) != width:
            continue
        # Group titles can be centered above repeated subcolumns. Only spread
        # them when the same child headings really repeat across every group.
        titles = [(j, v) for j, v in enumerate(row) if j and v]
        if (
            not ruled
            and i + 1 < header_count
            and 1 < len(titles) < width - 1
            and (width - 1) % len(titles) == 0
        ):
            child = rows[i + 1][1:]
            step = (width - 1) // len(titles)
            if (
                len(child) == width - 1
                and all(child)
                and child == child[:step] * len(titles)
                and all(1 + g * step <= idx <= step * (g + 1) for g, (idx, _) in enumerate(titles))
            ):
                row = [row[0]] + [text for _, text in titles for _ in range(step)]
        for j, label in enumerate(row):
            if label:
                headings[j].append(label)
            elif j and i + 1 < header_count and len(rows[i + 1]) == width and rows[i + 1][j]:
                # Carry a spanning group heading only over child labels.
                if ruled:
                    # None is the covered part of a merged cell. An explicit
                    # empty string starts a separate cell and stops the span.
                    if label is not None:
                        continue
                    parent = next((row[k] for k in range(j - 1, 0, -1) if row[k] is not None), None)
                else:
                    parent = next((row[k] for k in range(j - 1, 0, -1) if row[k]), None)
                if parent:
                    headings[j].append(parent)
    table["column_headers"] = headings


def _overlap(a, b):
    a, b = pdf.Rect(a), pdf.Rect(b)
    ix = (a & b).get_area()
    return ix / max(1, a.get_area() + b.get_area() - ix)


def _parallel_parts(lines, bbox):
    """Two captions on the same tier can identify two side-by-side tables."""
    area = pdf.Rect(bbox)
    titles = []
    inside = []
    for line in lines:
        rect = pdf.Rect(line["bbox"])
        if line.get("dir", (1, 0)) != (1, 0):
            continue
        if (
            area.y0 - 50 <= rect.y0 <= area.y0 + 2
            and area.x0 - 10 <= rect.x0 < area.x1 - 0.2 * area.width
            and (m := CAPTION.match(_display_line(line)))
            and (len(_display_line(line)) < 20 or any(s.get("flags", 0) & 16 for s in line["spans"]))
        ):
            titles.append((rect.x0, rect.y0, m[0].strip().casefold()))
        if area.contains(rect.tl + (rect.br - rect.tl) * 0.5):
            inside.append(rect)
    titles.sort()
    if (
        len(titles) != 2
        or titles[0][2] == titles[1][2]
        or abs(titles[0][1] - titles[1][1]) > 20
        or titles[0][0] > area.x0 + 0.09 * area.width
        or not 0.28 <= (titles[1][0] - area.x0) / area.width <= 0.72
    ):
        return [bbox]
    left = [r for r in inside if r.x1 < titles[1][0] - 2]
    right = [r for r in inside if r.x0 >= titles[1][0] - 2]
    if len(left) + len(right) != len(inside) or min(len(left), len(right)) < 5:
        return [bbox]
    edge = max(r.x1 for r in left)
    start = min(r.x0 for r in right)
    if start - edge < 4 or abs(start - titles[1][0]) > 10:
        return [bbox]
    return [[area.x0, area.y0, edge + 1, area.y1], [start - 1, area.y0, area.x1, area.y1]]


def _adjacent_rules(page, caption, area):
    """A left caption sometimes shares its first line with the table's top rule."""
    if not page:
        return None
    rules = []
    for shape in page.get_drawings():
        rect = shape["rect"]
        if (
            rect.height <= 1
            and rect.width >= 10
            and area.x0 <= rect.x0
            and rect.x1 <= area.x1 + 5
            and caption.y0 - 4 <= rect.y0 <= caption.y1
        ):
            rules.append(rect)
    if not rules:
        return None
    left = min(r.x0 for r in rules)
    right = max(r.x1 for r in rules)
    if (
        left > caption.x1 + 4
        and left - area.x0 > 0.12 * area.width
        and right - left > 0.5 * area.width
        and sum(r.width for r in rules) >= 0.9 * (right - left)
    ):
        return left - 1, min(r.y0 for r in rules)
    return None


def _split_regions(lines, bbox, page=None):
    """Split a layout region that spans two separately captioned tables."""
    area = pdf.Rect(bbox)
    breaks = []
    notes = []
    for line in lines:
        rect = pdf.Rect(line["bbox"])
        if (
            line.get("dir", (1, 0)) != (1, 0)
            or not area.intersects(rect)
            or rect.x0 > area.x0 + 0.18 * area.width
            or rect.x0 < area.x0 - 15
        ):
            continue
        text = _display_line(line)
        if re.match(r"^(?:notes?|注)[.:：]?\s*$", text, re.IGNORECASE):
            notes.append(rect.y0)
        if (
            CAPTION.match(text)
            and (area.y0 + 18 < rect.y0 < area.y1 - 22)
            and (len(text) < 18 or any(s.get("flags", 0) & 16 for s in line["spans"]))
        ):
            breaks.append(rect)
    if not breaks:
        return [bbox]
    result = []
    top = area.y0
    left = area.x0
    for caption in sorted(breaks, key=lambda r: r.y0):
        end = min([caption.y0] + [y for y in notes if top + 15 < y < caption.y0])
        if end - top >= 15:
            result.append([left, top, area.x1, end])
        left, top = _adjacent_rules(page, caption, area) or (area.x0, caption.y1)
    if area.y1 - top >= 15:
        result.append([left, top, area.x1, area.y1])
    return result if len(result) > 1 else [bbox]


def _separate_stubs(table, collapsed):
    """Look for several verbatim rows where only the two left labels were fused."""
    width = table.get("column_count", 0)
    if table["method"] != "coordinates" or width < 4 or table is collapsed:
        return False
    merged = {
        tuple(_key(s) for s in row)
        for row in collapsed["rows"]
        if len(row) == width - 1 and row[0] and re.search(r"<br\s*/?>|\n", row[0], re.IGNORECASE)
    }
    matches = set()
    for row in table["rows"]:
        if len(row) != width or not all(row) or not _shape(row):
            continue
        key = (_key(row[0]) + _key(row[1]), *[_key(v) for v in row[2:]])
        if key in merged:
            matches.add(key)
    return len(matches) >= 2


def _preserves_grid(ruled, inferred):
    """Prefer explicit blanks and merged headings when the ink agrees cell for cell.

    A collapsed row can score *higher* because _supported requires non-empty
    cells. A border is useful only if it preserves every printed value in place.
    """
    if (
        ruled["method"] != "rules"
        or ruled["irregular"]
        or inferred["method"] != "coordinates"
        or not inferred["irregular"]
        or inferred["orientation"]
    ):
        return False
    rows = ruled["rows"]
    if (
        len(rows[0]) != max(map(len, inferred["rows"]))
        or len(rows) > len(inferred["rows"])
        or not any(not value for row in rows for value in row)
        or not all(map(any, rows))
        or not all(map(any, zip(*rows, strict=True)))
    ):
        return False
    cells = defaultdict(list)
    for row, boxes in zip(rows, ruled["cell_boxes"], strict=True):
        for value, box in zip(row, boxes, strict=True):
            if value and not box:
                return False
            if value:
                cells[value].append(pdf.Rect(box))
    for row, boxes in zip(inferred["rows"], inferred["cell_boxes"], strict=True):
        for value, box in zip(row, boxes, strict=True):
            if not value:
                continue
            if not box:
                return False
            # A font's ascenders/descenders can cross a horizontal rule in
            # closely spaced rows. Keep the full width and the vertical center.
            x0, y0, x1, y1 = box
            middle = (y0 + y1) / 2
            matches = [
                cell
                for cell in cells[value]
                if cell.x0 <= x0 < x1 <= cell.x1
                and cell.y0 < middle < cell.y1
                and min(y1, cell.y1) - max(y0, cell.y0) > 0.75 * (y1 - y0) > 0
            ]
            if len(matches) != 1:
                return False
            cells[value].remove(matches[0])
    return not any(cells.values())


def _bordered_regions(page, lines, native):
    """Recover an otherwise missed ruled table adjoining a numbered caption.

    Some journals draw the cell borders as hundreds of short segments. A
    connected region can still be useful if the text forms an independent grid.
    """
    captions = [pdf.Rect(line["bbox"]) for line in lines if CAPTION.match(_display_line(line))]
    if not captions:
        return []
    result = []
    for area in page.cluster_drawings():
        if (
            area.width < 80
            or area.height < 20
            or area.get_area() > 0.85 * page.rect.get_area()
            or not any(
                abs(r.x0 - area.x0) < 24 and (-2 <= r.y0 - area.y1 < 25 or -2 <= area.y0 - r.y1 < 25)
                for r in captions
            )
        ):
            continue
        table = _coordinate_table(lines, area)
        if not table or table["column_count"] < 3 or not _assess(table, native):
            continue
        matching = [r for r in table["rows"] if len(r) == table["column_count"]]
        if len(matching) < 2 or not any(
            not any(c.isdigit() for v in r if v for c in v) and sum(bool(v) for v in r) >= 2 for r in matching
        ):
            continue
        table["region_source"] = "vector-borders"
        result.append((list(area), [table]))
    return result


def select_tables(page, chunk, warnings):
    native = _key(page.get_text())
    lines = [line for block in page.get_text("dict", flags=0)["blocks"] for line in block.get("lines", ())]
    regions = []
    for box in chunk.get("page_boxes", ()):
        if box["class"] != "table":
            continue
        areas = [
            part for area in _split_regions(lines, box["bbox"], page) for part in _parallel_parts(lines, area)
        ]
        start, end = box["pos"]
        for area in areas:
            candidates = [_coordinate_table(lines, area)]
            if len(areas) == 1:
                candidates.append(_markdown_table(chunk["text"][start:end], area))
            regions.append((area, [v for v in candidates if v]))
    try:
        ruled = _ruled_tables(page, lines)
    except (
        RuntimeError,
        ValueError,
        IndexError,
        KeyError,
        TypeError,
        AttributeError,
        ArithmeticError,
    ) as exc:
        warnings.append(f"table-rules: {type(exc).__name__}")
        ruled = []
    # Never let one excellent table replace an unrelated second table on the page.
    regions_count = len(regions)
    for candidate in ruled:
        area = candidate["bbox"]
        if (
            sum(
                (pdf.Rect(area) & pdf.Rect(b)).get_area() > 0.5 * pdf.Rect(b).get_area()
                for b, _ in regions[:regions_count]
            )
            > 1
        ):
            # Large border rectangles may span a second table and its notes.
            continue
        best = max(
            ((_overlap(area, b), i) for i, (b, _) in enumerate(regions[:regions_count])), default=(0, None)
        )
        if best[0] >= 0.4:
            original, choices = regions[best[1]]
            # A ruled inner block can omit the entire first column (group labels).
            # It cannot replace a wider complete table in that case.
            if not (
                area[0] - original[0] > 0.1 * (original[2] - original[0])
                and any(t.get("column_count", 0) > len(candidate["rows"][0]) for t in choices)
            ):
                choices.append(candidate)
        elif not regions_count or (best[0] < 0.05 and _assess(candidate, native)):
            regions.append((area, [candidate]))
    if not regions:
        regions = _bordered_regions(page, lines, native)
    results = []
    for area, candidates in regions:
        if not candidates:
            continue
        scored = [(_assess(t, native), t) for t in candidates]
        score, best = max(scored, key=lambda pair: (pair[0], len(pair[1]["supported_rows"])))
        for count, candidate in scored:
            if count and _separate_stubs(candidate, best):
                score, best = count, candidate
                break
        for count, candidate in scored:
            if count and _preserves_grid(candidate, best):
                score, best = count, candidate
                break
        if score == 0:
            if "table-needs-review" not in warnings:
                warnings.append("table-needs-review")
            best = next((v for v in candidates if v.get("orientation")), None) or next(
                (v for v in candidates if v["method"] == "markdown"), candidates[0]
            )
        best["candidate_support"] = {t["method"]: s for s, t in scored}
        _annotate(best)
        results.append(best)
    if not results:
        warnings.append("table-not-found")
    return results
