"""Reflow text for quotations without changing the reader API."""

import itertools
import re
from statistics import median

from . import reading
from .tables import CAPTION

_CJK = re.compile(r"[ぁ-ゖァ-ヺー一-龯々]")
_STOP = re.compile(r"[。！？!?：:．.]([」』”’）)])?$")
_NEW = re.compile(r"^(?:[・•●◆■]|[【「『]|図表?\s*\d|表\s*\d|[①-⑳]|[（(][\dA-Za-z]+[）)])")


def _vertical(page, omitted, data, trace=None):
    # In vertical Japanese a column runs top-to-bottom and columns run right-to-left.
    # A sideways caption or individual vertical label must not reorder a horizontal article.
    if page.rotation:
        return None
    vertical = []
    sources = {} if trace is not None else None
    total = 0
    for b in data["blocks"]:
        if b["number"] in omitted:
            continue
        for index, line in enumerate(b.get("lines", ())):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if not text:
                continue
            total += len(text)
            if line.get("wmode") == 1 or line["dir"][1] > 0.97:
                x, y, x1, y1 = line["bbox"]
                vertical.append(((x + x1) / 2, y, y1, max(1, x1 - x), text))
                if trace is not None:
                    sources[id(vertical[-1])] = (b["number"], index)
    if len(vertical) < 2 or sum(len(item[-1]) for item in vertical) < total * 0.95:
        return None
    if not any(_CJK.search(t[-1]) for t in vertical):
        return None
    columns = []
    em = median(item[3] for item in vertical)
    for item in sorted(vertical, key=lambda item: (-item[0], item[1])):
        if not columns or abs(columns[-1][0][0] - item[0]) > 0.48 * em:
            columns.append([])
        columns[-1].append(item)
    if len(columns) < 2:
        return None
    # Leave mixed layouts intact rather than dropping a short horizontal annotation.
    if sum(len(t[-1]) for t in vertical) != total:
        return None
    for col in columns:
        col.sort(key=lambda p: p[1])
        if trace is not None:
            for item in col:
                trace.vertical(item[-1], sources[id(item)])
    return "\n".join("".join(item[-1] for item in col) for col in columns)


def _continue(prev, cur, peers):
    if prev.math or cur.math or prev.equation or cur.equation or prev.style != cur.style:
        return False
    em = max(prev.size, cur.size)
    if em < 1 or abs(prev.size - cur.size) > 0.15 * em:
        return False
    if not 0.7 * em < cur.y - prev.y < 2.15 * em or prev.right - prev.x < 12 * em:
        return False
    if not _CJK.match(cur.text) or _NEW.match(cur.text):
        return False
    if _STOP.search(prev.text):
        # A sentence can fill an indented first line exactly. Require another
        # such indent and a continuing left edge at the same line spacing.
        if not (
            prev.text.endswith("。")
            and 0.8 * em <= prev.x - cur.x <= 1.2 * em
            and abs(prev.right - cur.right) < 0.5 * em
        ):
            return False
        same = [p for p in peers if p.style == prev.style and abs(p.size - prev.size) < 0.15 * em]
        return any(
            p is not prev and abs(p.x - prev.x) < 0.2 * em and abs(p.right - prev.right) < 0.5 * em
            for p in same
        ) and any(
            abs(p.x - cur.x) < 0.2 * em and abs((p.y - cur.y) - (cur.y - prev.y)) < 0.2 * em for p in same
        )
    if abs(prev.x - cur.x) > 0.6 * em or not _CJK.search(prev.text[-1:]):
        return False
    # Consecutive short independent headings must not be merged. The preceding
    # line has to fill a column whose edge repeats elsewhere on this page.
    return sum(abs(p.right - prev.right) < 0.8 * em and abs(p.x - prev.x) < 1.4 * em for p in peers) >= 3


def _leading_table(rows, width, trace=None):
    """Keep full-width rows above two-column Japanese prose together."""
    if not rows or not CAPTION.match(min(rows, key=lambda x: x.y).text):
        return "", rows
    bands = []
    for line in sorted(rows, key=lambda v: (v.y + v.bottom) / 2):
        if not bands or abs(line.y + line.bottom - bands[-1][0].y - bands[-1][0].bottom) > line.size:
            bands.append([])
        bands[-1].append(line)
    data = []
    for i, band in enumerate(bands):
        band.sort(key=lambda x: x.x)
        if (
            len(band) >= 5
            and band[-1].right - band[0].x > 0.55 * width
            and sum(bool(re.fullmatch(r"[−+\-]?\d+(?:\.\d+)?%?", x.text)) for x in band) >= 3
        ):
            data.append(i)
    if len(data) < 3 or data[0] > 7 or any(b - a > 3 for a, b in itertools.pairwise(data)):
        return "", rows
    stop = data[-1] + 1
    if any(len(x.text) > 60 for band in bands[:stop] for x in band):
        return "", rows
    selected = {id(x) for band in bands[:stop] for x in band}
    if trace is not None:
        for band in bands[:stop]:
            for cell in band:
                trace.row(cell)
    table = "\n".join("\t".join(x.text for x in band) for band in bands[:stop])
    return table, [x for x in rows if id(x) not in selected]


def _space_table_cells(parts, groups):
    """Keep visible gaps between a Japanese row label and the following cells."""
    for i, caption in enumerate(parts):
        if not CAPTION.match(caption):
            continue
        numeric = 0
        end = i + 1
        while end < len(groups):
            row = groups[end]
            if len(row) < 2 or any(
                abs(a.y - b.y) > 0.4 * a.size or b.x - a.right < a.size for a, b in itertools.pairwise(row)
            ):
                break
            numeric += sum(bool(re.fullmatch(r"[−+\-]?\d+(?:\.\d+)?%?", c.text)) for c in row) >= 2
            end += 1
        if numeric >= 2:
            for j in range(i + 1, end):
                spaced = " ".join(c.text for c in groups[j])
                if spaced.replace(" ", "") == parts[j].replace(" ", ""):
                    parts[j] = spaced


def reflow(page, omitted, *, trace=None):
    data = page.get_text("dict", flags=reading.FLAGS)
    vertical = _vertical(page, omitted, data, trace)
    if vertical:
        return vertical, "vertical"
    groups = []
    toc = {}
    lines = list(reading.lines(page, set(), margin_blocks=omitted, data=data, trace=trace))
    lines = reading.repair_note_markers(page, lines, trace=trace, clean_bell=True, data=data)
    del data
    table, lines = _leading_table(lines, page.rect.width, trace) if not page.rotation else ("", lines)
    value = reading.paragraphs_from_lines(
        page, lines, groups, toc, margin_blocks=omitted, trace=trace, notes_prepared=True
    )
    if table:
        table += "\n\n" if value else ""
    # A raised ² may be sorted just after the opening parenthesis. Restore
    # the source sequence only when the native PDF independently shows it.
    if re.search(r"χ[（(]²\d", value):
        native = "".join(page.get_text().split())

        def statistic(m):
            original = "χ²" + m[1] + m[2]
            return original if original in native else m[0]

        value = re.sub(r"χ([（(])²(\d+[）)])", statistic, value)
    parts = value.split("\n\n")
    if trace is not None:
        trace.paragraphs(parts, groups, toc)
    if not groups or len(groups) != len(parts) or toc:
        return table + value, "reading"
    _space_table_cells(parts, groups)
    peers = [line for g in groups for line in g if _CJK.search(line.text)]
    result = [parts[0]]
    for i, part in enumerate(parts[1:], 1):
        a, b = groups[i - 1], groups[i]
        if a and b and _continue(a[-1], b[0], peers):
            result[-1] += part
        else:
            result.append(part)
    return table + "\n\n".join(result), "reading"
