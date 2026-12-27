"""Put positioned PDF lines in reading order and keep their paragraph and TOC anchors."""

import re
import unicodedata
from collections import Counter
from dataclasses import replace
from itertools import groupby, pairwise
from typing import NamedTuple

import pymupdf as pdf

from .paper_math import (
    CJK,
    CMEX_FONT,
    EQUATION_NO,
    INLINE_MATH_FONT,
    INLINE_MATH_SYMBOL,
    NEW_TX,
    SUPERSCRIPT,
    TRUNCATED,
    inline_math_line,
)

FLAGS = pdf.TEXTFLAGS_DICT & ~(pdf.TEXT_PRESERVE_IMAGES | pdf.TEXT_PRESERVE_LIGATURES)
ACTUALTEXT_NOTES_VERSION = 1
NOTE = re.compile(
    r"^(?:\d{1,3}\s+\D|[∗*†‡]|E-?mail address|https?://doi\.org/|Received \d|Available online )",
    re.IGNORECASE,
)
SECTION = re.compile(r"^\d+(?:\.\d+)*\.?\s+\D")
BULLET = re.compile(r"^(?:[•▪●◦]|\d+[.)]|[a-z]\))\s+")
# A wrap at a compound's own hyphen is ambiguous in a PDF.
COMPOUND = re.compile(
    r"(?:\b(?:self|non|pre|post|well|within|between|cross|long|short|high|low|two|three|multi)-|-(?:based|specific|related|level|term|scale|year|reported|effects?)\b)",
    re.IGNORECASE,
)


def join_lines(a, b):
    if a.endswith("\u00ad"):
        return a[:-1] + b
    if a.endswith("-") and b[0].islower() and a[-2:-1].isalpha():
        word = a.split()[-1] + b.split()[0]
        return (a if COMPOUND.search(word) else a[:-1]) + b
    if CJK.match(a[-1]) or CJK.match(b[0]) or a[-1] in "([/-‐" or b[0] in ",.;:!?)]":
        return a + b
    return a + " " + b


def margin(y0, y1, height):
    if y1 < height * 0.08:
        return "top"
    if y0 > height * 0.92:
        return "bottom"


def upright(page, box, line=None):
    # The text layer of upside-down scans uses unrotated coordinates.
    # Some OCR engines also emit flipped vertical bboxes on dir=(-1,0) lines
    # where origin_y sits near bbox.y1 instead of y0.
    if page.rotation != 180:
        return box
    x0, y0, x1, y1 = box
    if line is not None and line.get("dir", (1, 0))[0] < -0.5:
        spans = line.get("spans") or ()
        if spans:
            oy = max(spans, key=lambda s: len(s["text"].strip()))["origin"][1]
            if (oy - y0) > (y1 - oy) + 1.0:
                y0, y1 = 2 * oy - y1, 2 * oy - y0
    return tuple(pdf.Rect(x0, y0, x1, y1) * page.rotation_matrix)


def _head_key(text):
    normalized = " ".join(text.split())
    stripped = re.sub(r'^[\s\'’`"|｜]*\d{1,5}\s+|\s+\d{1,5}[\s\'’`"|｜]*$', "", normalized)
    stripped = stripped.strip(" '’`\"|｜")
    return stripped or normalized


def running_heads(doc):
    """Recognize repeating margin text, counting each page only once."""
    counts = Counter()
    for i in range(min(8, len(doc))):
        page = doc[i]
        height = page.cropbox.height
        flipped = page.rotation == 180
        found = set()
        for block in page.get_text("blocks", flags=FLAGS):
            box = upright(page, block[:4]) if flipped else block
            if side := margin(box[1], box[3], height):
                found.add((side, _head_key(block[4])))
        counts.update(found)
    return {key for key, count in counts.items() if count >= 3}


def single_column(rows):
    """Some PDFs paint formulas last, or store their text from bottom to top."""
    result, row = [], []
    for line in sorted(rows, key=lambda l: (l.y + l.bottom) / 2):
        if row and line.y + line.bottom - row[0].y - row[0].bottom > row[0].size:
            result.extend(sorted(row, key=lambda l: l.x))
            row = []
        row.append(line)
    result.extend(sorted(row, key=lambda l: l.x))
    return [(0, l) for l in result]


def column_order(rows, width):
    """Use two columns only with overlapping runs of long lines on both sides."""
    left = [l for l in rows if l.right <= width * 0.51 and l.right - l.x > width * 0.26]
    right = [l for l in rows if l.x >= width * 0.49 and l.right - l.x > width * 0.26]
    wide = sum(l.right - l.x > width * 0.6 for l in rows)
    if (
        min(len(left), len(right)) < 2
        or wide > min(len(left), len(right))
        or max(min(l.y for l in col) for col in (left, right))
        >= min(max(l.bottom for l in col) for col in (left, right))
    ):
        return single_column(rows)
    middle = (max(l.right for l in left) + min(l.x for l in right)) / 2
    # Full-width headings or captions separate independent column pairs.
    out, band = [], []
    blocks = [list(group) for _, group in groupby(rows, key=lambda l: l.block)]
    for block in sorted(blocks, key=lambda b: (b[0].y, b[0].x)):
        if any(l.x < middle - width * 0.02 and l.right > middle + width * 0.02 for l in block):
            out.extend(sorted(band, key=lambda item: item[0]))
            band.clear()
            out.extend((0, l) for l in block)
        else:
            band.extend((1 if l.x < middle - width * 0.02 else 2, l) for l in block)
    return out + sorted(band, key=lambda item: item[0])


def access_strip(line, width):
    return (
        line.right - line.x < width * 0.05
        and line.bottom - line.y > width * 0.25
        and (line.right < width * 0.10 or line.x > width * 0.9)
        and re.match(r"Downloaded (?:from|by)\s", line.text, re.IGNORECASE)
    )


def _beside(line, candidates, padding):
    return any(m.y - padding <= line.bottom and line.y <= m.bottom + padding for m in candidates)


def margin_column_order(rows, width):
    """Separate narrow left/right margin-note columns from an asymmetric main body."""
    wide = []
    leaders = 0
    for line in rows:
        leaders += bool(re.search(r"(?:\s*[.．]){4,}|[…‥・･·]{4,}", line.text))
        if leaders >= 3 or TOC_HEAD.fullmatch(line.text.strip()):
            return None
        if line.right - line.x >= width * 0.42 and not line.equation:
            wide.append(line)
    if len(wide) < 4:
        return None
    lefts = sorted(l.x for l in wide)
    rights = sorted(l.right for l in wide)
    body_left = lefts[int((len(lefts) - 1) * 0.15)]
    body_right = rights[int((len(rights) - 1) * 0.85)]
    if body_right - body_left > width * 0.72:
        return None
    body_top = min(l.y for l in wide)
    body_bottom = max(l.bottom for l in wide)
    gutter = max(6.0, width * 0.012)
    left, right = [], []
    for line in rows:
        if line.right - line.x <= width * 0.25 and not EQUATION_NO.match(line.text):
            if line.right <= body_left - gutter:
                left.append(line)
            if line.x >= body_right + gutter:
                right.append(line)

    margins = []
    for side, candidates in (("left", left), ("right", right)):
        if not candidates or not any(body_top - 20 <= m.y <= body_bottom + 20 for m in candidates):
            continue
        if side == "right":
            if all(parse_toc_folio(m.text) for m in candidates):
                continue
            stop = min(m.x for m in candidates)
            start = stop - gutter
        else:
            start = max(m.right for m in candidates)
            stop = start + gutter
        # A margin line cannot cross the open gutter bounded by its own edge.
        if any(line.right > start and line.x < stop and _beside(line, candidates, 12) for line in rows):
            continue
        # Reject a table column with no wide prose line beside it.
        if any(_beside(line, candidates, 20) for line in wide):
            margins.extend(candidates)
    if not margins:
        return None
    margin_ids = {id(l) for l in margins}
    main_rows = [l for l in rows if id(l) not in margin_ids]
    return single_column(main_rows) + [(3, l) for _, l in single_column(margins)]


def _separate_strips(rows, width):
    body, strips = [], []
    for line in rows:
        (strips if access_strip(line, width) else body).append(line)
    return body, strips


def _columns(body, width):
    ordered = column_order(body, width)
    margin = margin_column_order(body, width) if all(col == 0 for col, _ in ordered) else None
    return ordered, margin


def article_order(page, rows, margin_split=None):
    body, strips = _separate_strips(rows, page.cropbox.width)
    return _article_order(page, body, strips, margin_split)


def _article_order(page, body, strips, margin_split=None, ordered=None):
    width = page.cropbox.width
    # A title page can have a narrow publisher sidebar beside a much wider abstract.
    if page.number < 2:
        edge = next(
            (l.x for l in body if l.text.casefold() == "abstract" and width * 0.30 < l.x < width * 0.47), None
        )
        if edge:
            left = [l for l in body if l.right < edge - width * 0.025]
            right = [l for l in body if l.x >= edge - width * 0.02]
            if (
                len(left) + len(right) == len(body)
                and len(left) >= 3
                and sum(l.right - l.x > width * 0.38 for l in right) >= 4
                and any(re.search(r"copyright|\bdoi\b|quick links|©", l.text, re.IGNORECASE) for l in left)
            ):
                return (
                    [(2, l) for _, l in single_column(right)]
                    + [(3, l) for _, l in single_column(left)]
                    + [(4, l) for l in strips]
                )
    if margin_split is not None:
        main_rows, side_rows = margin_split
        ordered = single_column(main_rows) + [(3, l) for _, l in single_column(side_rows)]
        return ordered + [(4, l) for l in strips]
    if ordered is None:
        ordered, asymmetric = _columns(body, width)
        if asymmetric is not None:
            ordered = asymmetric
    return ordered + [(4, l) for l in strips]


TOC_HEAD = re.compile(
    r"^(?:(?:[ivxlcdm]+|\d+)\s+)?(?:table\s+of\s+)?contents(?:\s+(?:[ivxlcdm]+|\d+))?$"
    r"|^目\s*次(?:\s*(?:\d+|[ivxlcdm]+))?$|^(?:\d+|[ivxlcdm]+)\s*目\s*次$"
    r"|^(?:list\s+of\s+(?:figures|tables)|図\s*目\s*次|表\s*目\s*次)$",
    re.IGNORECASE,
)
LEADER_ONLY = re.compile(r"^(?:[.．…‥・･·•]\s*){2,}$")
LEADER_TAIL = re.compile(r"(?:\s*[.．…‥・･·]){3,}\s*$|\s*[…‥・･·]{2,}\s*$")
LEADER_ABBREV_TAIL = re.compile(r"(\b(?:et al|etc|ed|eds|vol|no|vs)\.)\s+(?:[.．]\s*){3,}$", re.IGNORECASE)
TOC_FOLIO = re.compile(r"^(?:(?:page|p\.?|pp\.?)\s+)?(?:(\d{1,4})|([ivxlcdm]+))$", re.IGNORECASE)
TOC_INLINE = re.compile(
    r"^(.{2,}?)(?:(?:\s*[.．…‥・･·]){3,}\s*|\s*[…‥・･·]{2,}\s*)((?:(?:page|p\.?|pp\.?)\s+)?(?:\d{1,4}|[ivxlcdm]+))$",
    re.IGNORECASE,
)
TOC_NUM_CELL = re.compile(r"^[+\-−]?\d+(?:[.,]\d+)?%?(?:\s*\([+\-−]?\d+(?:[.,]\d+)?\))?$")
TOC_WORDS = re.compile(r"[A-Za-zぁ-んァ-ヿ一-鿿]")
TOC_LEADER_ANY = re.compile(r"(?:\s*[.．…‥・･·]){3,}|[…‥・･·]{2,}")
TOC_TABLE_CAPTION = re.compile(r"^(?:Table|表)\s*[A-Z]?\d+\b", re.IGNORECASE)
TOC_MAJOR = re.compile(
    r"^(?:第\s*[一二三四五六七八九十百\d]+\s*[部章]|Part\s+[IVX\d]+\b|Chapter\s+\d+\b|Appendix\b|\d{1,2}\.?\s+\D)",
    re.IGNORECASE,
)
TOC_PART = re.compile(r"^(?:第\s*[一二三四五六七八九十百\d]+\s*部|Part\s+[IVX\d]+)\b", re.IGNORECASE)
TOC_SECTION_START = re.compile(
    r"^(?:\d+(?:\.\d+)*\.?\s|第\s*[一二三四五六七八九十百\d]+\s*[部章]|Part\s+[IVX\d]+\b|Chapter\s+\d+\b|Appendix\b)",
    re.IGNORECASE,
)
TOC_FRONT_BACK = re.compile(
    r"^(?:preface|foreword|acknowledg(?:e)?ments?|references|bibliography|index|glossary|appendix|まえがき|はじめに|はしがき|序章|参考文献|引用文献|索引|あとがき|付録)\b",
    re.IGNORECASE,
)


def parse_toc_folio(text):
    t = unicodedata.normalize("NFKC", text.strip())
    m = TOC_FOLIO.fullmatch(t)
    if not m:
        return None
    if m[1]:
        v = int(m[1])
        return ("a", v) if 1 <= v <= 2500 else None
    s = m[2].lower()
    vals = {"i": 1, "v": 5, "x": 10, "l": 50, "c": 100, "d": 500, "m": 1000}
    total = prev = 0
    for ch in reversed(s):
        v = vals.get(ch, 0)
        if not v:
            return None
        total = total - v if v < prev else total + v
        prev = v
    return ("r", total) if 1 <= total <= 200 else None


def strip_toc_leader(text):
    m = LEADER_ABBREV_TAIL.search(text)
    if m:
        return (text[: m.start()] + m[1]).strip(), True
    cleaned, count = LEADER_TAIL.subn("", text)
    return cleaned.strip(), count > 0


def join_toc_cells(cells, typical):
    text = ""
    prev = None
    has_leader = False
    for cell in cells:
        if LEADER_ONLY.fullmatch(cell.text.strip()):
            has_leader = True
            continue
        piece, stripped = strip_toc_leader(cell.text)
        has_leader = has_leader or stripped
        if not piece:
            continue
        if prev is None:
            text = piece
        elif cell.x - prev.right > typical * 0.35:
            text = text + " " + piece
        else:
            text = join_lines(text, piece)
        prev = cell
    return text.strip(), has_leader


def _hanging_indents(order, typical):
    """Detect columns formatted with hanging-indent entries (e.g. APA references)."""
    by_col = {}
    for col, line in order:
        by_col.setdefault(col, []).append(line)
    result = {}
    for col, seq in by_col.items():
        if len(seq) < 4:
            continue
        pairs = {}
        same_x = Counter()
        for a, b in pairwise(seq):
            dy = b.y - a.y
            if abs(a.size - b.size) >= typical * 0.12 or not 0.55 * typical < dy < 2.2 * typical:
                continue
            dx = b.x - a.x
            if typical * 0.9 <= dx <= typical * 5.5:
                key = (round(a.x / 3) * 3, round(b.x / 3) * 3)
                pairs.setdefault(key, []).append((a, b, dy))
            elif abs(dx) <= typical * 0.5:
                same_x[round(b.x / 3) * 3] += 1
        best = None
        for (x0, x1), items in pairs.items():
            if len(items) < 2:
                continue
            x1_runs = same_x.get(x1, 0)
            x0_runs = same_x.get(x0, 0)
            # Hanging-indent columns (e.g. APA references) repeat x1->x1 continuations
            # and almost always step from x0 to x1 rather than x0 to x0 (unlike prose + block quotes).
            if x1_runs < 1 or x0_runs > x1_runs or len(items) < x0_runs * 2:
                continue
            if len(items) < 3 and x0_runs > 0:
                continue
            dys = sorted(dy for _, _, dy in items)
            med_dy = dys[len(dys) // 2]
            score = (len(items), x1_runs)
            if best is None or score > best[0]:
                best = (score, (x0, x1, med_dy))
        if best:
            result[col] = best[1]
    return result


def _collect_paragraphs(order, typical, notes, parts, groups):
    hanging_cols = _hanging_indents(order, typical)
    prev = None
    prev_col = 0
    for col, line in order:
        count = len(parts)
        if prev:
            next_col = prev_col == 1 and col == 2
            same_style = abs(line.size - prev.size) < typical * 0.12
            continues = (
                line.text[0].islower() or CJK.match(line.text[0]) or prev.text.endswith(("-", "\u00ad"))
            )
            height = (
                4.25
                if any("∑_" in t for t in prev.expressions)
                else 3.5
                if prev.math
                else 2.85
                if CJK.search(prev.text)
                else 2.1
            )
            adjacent = 0.55 * typical < line.y - prev.y < height * typical
            if CJK.search(prev.text) and re.match(r"^[（(A-Za-z∑∫]", line.text):
                continues = True
            inline = (
                col == prev_col
                and line.x >= prev.right - typical * 1.9
                and abs(line.y + line.bottom - prev.y - prev.bottom) <= typical
            )
            jp_bullet = bool(re.match(r"^(?:[・●○■□◆◇※]|[（(]\d+[）)]|[①-⑳])", line.text))
            wide_enough = len(prev.text) > 24 or (
                CJK.search(prev.text)
                and prev.x >= line.x + typical * 0.5
                and prev.right - prev.x >= typical * 14
                and prev.right >= line.right - typical * 2.5
                and len(prev.text) >= (prev.right - prev.x) / typical * 0.75
            )
            hang = hanging_cols.get(col) if col == prev_col else None
            at_hang_start = bool(
                hang
                and abs(line.x - hang[0]) <= typical * 0.6
                and line.y > prev.y + typical * 0.35
                and (
                    abs(prev.x - hang[1]) <= typical * 0.6
                    or abs(prev.x - hang[0]) <= typical * 0.6
                    and re.search(r"[.!?。！？]$", prev.text)
                )
            )
            hanging = bool(
                hang
                and same_style
                and abs(line.x - hang[1]) <= typical * 0.6
                and (abs(prev.x - hang[0]) <= typical * 0.6 or abs(prev.x - hang[1]) <= typical * 0.6)
                and 0.55 * typical < line.y - prev.y <= hang[2] * 1.4
            )
            wrapped = (
                same_style
                and continues
                and not jp_bullet
                and not re.search(r"[.!?。！？]$", prev.text)
                and (
                    next_col
                    or (col == prev_col and adjacent and line.x <= prev.x + typical * 0.5 and wide_enough)
                )
            )
            same_block = (
                prev.block == line.block
                and col == prev_col
                and (line.y > prev.y + typical * 0.35 or line.text[0] in ",;")
            )
            heading = prev.style != line.style and (SECTION.match(prev.text) or SECTION.match(line.text))
            if (
                (hanging or ((same_block or wrapped or inline) and not at_hang_start))
                and not heading
                and not BULLET.match(line.text)
                and not (prev.equation or line.equation)
                and (prev.block in notes) == (line.block in notes)
                and not (line.block in notes and NOTE.match(line.text))
            ):
                parts[-1] = join_lines(parts[-1], line.text)
            else:
                parts.append(line.text)
        else:
            parts.append(line.text)
        if groups is not None:
            if len(parts) > count:
                groups.append([])
            groups[-1].append(line)
        prev, prev_col = line, col


class _TocRow(NamedTuple):
    """One printed row. Only an entry has a folio, and a row of bare leaders has no title."""

    col: int
    cells: list
    title: str
    folio_text: str = ""
    folio: tuple | None = None
    dotted: bool = False
    heading: bool = False


def _toc_rows(order, width, typical):
    """Collect the lines sharing a baseline, then read each printed row from left to right."""
    printed = []
    middle = 0
    for col, line in order:
        center = (line.y + line.bottom) / 2
        if printed and printed[-1][0] == col and abs(center - middle) <= typical * 0.65:
            printed[-1][1].append(line)
        else:
            printed.append((col, [line]))
            middle = center
    return [_toc_row(col, sorted(cells, key=lambda l: l.x), width, typical) for col, cells in printed]


def _toc_row(col, cells, width, typical):
    joined = " ".join(l.text for l in cells).strip()
    if not joined:
        return _TocRow(col, cells, "")
    if TOC_HEAD.fullmatch(joined) and (
        len(cells) == 1 or max(b.x - a.right for a, b in pairwise(cells)) < typical * 2.0
    ):
        return _TocRow(col, cells, joined, heading=True)
    *title_cells, last = cells
    if title_cells and (folio := parse_toc_folio(last.text)):
        title, dotted = join_toc_cells(title_cells, typical)
        spaced = last.x - title_cells[-1].right >= typical * 0.55 and last.right >= width * 0.45
        # A leading section number accounts for one numeric cell; any more indicate a data table.
        numbers = sum(bool(TOC_NUM_CELL.fullmatch(c.text.strip())) for c in title_cells)
        allowed = 1 if re.fullmatch(r"\d+(?:\.\d+)*\.?", title_cells[0].text.strip()) else 0
        if (dotted or spaced) and numbers <= allowed and len(TOC_WORDS.findall(title)) >= 2:
            return _TocRow(col, cells, title, last.text.strip(), folio, dotted)
    inline = TOC_INLINE.fullmatch(joined)
    if inline and (folio := parse_toc_folio(inline[2])):
        title, _ = strip_toc_leader(inline[1])
        if len(TOC_WORDS.findall(title)) >= 2:
            return _TocRow(col, cells, title, inline[2].strip(), folio, dotted=True)
    title, _ = join_toc_cells(cells, typical)
    return _TocRow(col, cells, title)


def _mostly_ascending(numbers):
    if len(numbers) < 3 or len(set(numbers)) < 2:
        return False
    return sum(a <= b for a, b in pairwise(numbers)) / (len(numbers) - 1) >= 0.78


def _aligned_toc_entries(page, rows, typical):
    """Return the entries whose folios line up, or none if the page is not a contents list."""
    # Quantize each candidate's folio edge before rejecting short lists, as a
    # malformed edge must still trigger the page reader's normal fallback.
    entries = [(i, (row.col, round(row.cells[-1].right / 4) * 4)) for i, row in enumerate(rows) if row.folio]
    has_header = any(row.heading for row in rows[:6])
    minimum = 3 if has_header else 5
    if len(entries) < minimum:
        return []
    common = Counter(edge for _, edge in entries).most_common(2)
    aligned = [
        i
        for i, (col, x) in entries
        if any(col == c and abs(x - edge) <= max(12, typical * 1.5) for (c, edge), _ in common)
    ]
    if len(aligned) < max(minimum, len(entries) * 0.65):
        return []
    dotted = sum(rows[i].dotted for i, _ in entries)
    return aligned if has_header or _toc_without_heading(page, rows, aligned, dotted) else []


def _toc_without_heading(page, rows, aligned, dotted):
    """Tell an untitled contents list from year timelines, labeled tables and body pages."""
    folios = {"a": [], "r": []}
    for i in aligned:
        kind, number = rows[i].folio
        folios[kind].append(number)
    arabic = folios["a"]
    if dotted < 2:
        if arabic and all(1800 <= v <= 2150 for v in arabic):
            return False
        doc_pages = len(page.parent) if getattr(page, "parent", None) is not None else 0
        if doc_pages and arabic and max(arabic) > doc_pages + 40:
            return False
        above = rows[max(0, aligned[0] - 4) : aligned[0]]
        if any(not row.folio and TOC_TABLE_CAPTION.match(row.title) for row in above):
            return False
    if dotted < 6 and page.number >= 35:
        return False
    if dotted < 4 and len(aligned) < sum(bool(row.title) for row in rows) * 0.5:
        return False
    return dotted >= 4 or any(_mostly_ascending(numbers) for numbers in folios.values())


def _wraps_into_next(rows, index, aligned, typical):
    """Recognize the first line of an entry whose folio is printed on the following row."""
    if index + 1 not in aligned:
        return False
    row, entry = rows[index : index + 2]
    first, below = row.cells[0], entry.cells[0]
    if (
        not row.title
        or row.folio
        or row.heading
        or row.col != entry.col
        or TOC_PART.match(row.title)
        or TOC_SECTION_START.match(entry.title)
        or abs(first.size - below.size) > typical * 0.15
        or first.style != below.style
        or not 0 < below.y - first.y < typical * 2.2
        or below.x < first.x - typical * 0.5
    ):
        return False
    if index - 1 not in aligned:
        return True
    # Do not attach an author/subtitle line that sits closer to the previous entry than to the next.
    gap_above = first.y - max(l.bottom for l in rows[index - 1].cells)
    gap_below = below.y - max(l.bottom for l in row.cells)
    # An unavailable (NaN) gap cannot establish that the previous entry is closer.
    closer_to_previous = gap_below > gap_above + typical * 0.2
    return not closer_to_previous


def _toc_level(title, first, left, typical):
    if number := re.match(r"^(\d+(?:\.\d+){1,4})\.?\s", title):
        return min(2, number[1].count("."))
    major = TOC_MAJOR.match(title) or TOC_FRONT_BACK.match(title) or first.style & 16
    if major or first.x <= left + typical * 0.7:
        return 0
    return 1 if first.x <= left + typical * 2.5 else 2


def toc_paragraphs(page, order, typical, notes):
    """Detect printed table-of-contents spans and format only the TOC span."""
    if len(order) < 4:
        return None
    rows = _toc_rows(order, page.cropbox.width, typical)
    aligned = _aligned_toc_entries(page, rows, typical)
    if not aligned:
        return None
    start, end = aligned[0], aligned[-1] + 1
    aligned = set(aligned)
    # Preserve the index set's iteration order when a position is not finite.
    left = min(rows[i].cells[0].x for i in aligned)
    if start and _wraps_into_next(rows, start - 1, aligned, typical):
        start -= 1
    # Include the closest contents heading within three rows above the list.
    start = max((i for i in range(max(0, start - 3), start) if rows[i].heading), default=start)

    parts, groups, toc = [], [], {}

    def collect_body(body):
        lines = [(row.col, line) for row in body for line in row.cells]
        _collect_paragraphs(lines, typical, notes, parts, groups)

    collect_body(rows[:start])
    wrapped = None
    for index, row in enumerate(rows[start:end], start):
        if not row.title:
            continue
        if _wraps_into_next(rows, index, aligned, typical):
            wrapped = row
            continue
        title, cells = row.title, row.cells
        if wrapped:
            title, cells = join_lines(wrapped.title, title), wrapped.cells + cells
            wrapped = None
        if index in aligned:
            level = _toc_level(title, cells[0], left, typical)
            toc[len(parts)] = {"folio": row.folio_text, "level": level, "dotted": row.dotted}
        parts.append(f"{title} {row.folio_text}" if row.folio else title)
        groups.append(cells)
    collect_body(rows[end:])
    return parts, groups, toc


def _matching_line(rows, line):
    """A change to ActualText can change block IDs. Compare page-space boxes."""
    matches = [
        row
        for row in rows
        if all(
            abs(a - b) < 1
            for a, b in zip(row["bbox"], (line.x, line.y, line.right, line.bottom), strict=True)
        )
    ]
    if len(matches) != 1:
        return ()
    spans = matches[0]["spans"]
    if spans and "chars" in spans[0]:
        return [dict(s, text="".join(c["c"] for c in s["chars"])) for s in spans]
    return spans


def _unmarked_superscript_digits(spans):
    non_blank = [s for s in spans if s["text"].strip()]
    if not non_blank:
        return 0
    base = max(non_blank, key=lambda s: s["size"])
    size = max(base["size"], 0.01)
    return sum(
        not (s["flags"] & 1)
        and s["size"] < 0.86 * size
        and (s["origin"][1] - base["origin"][1]) / size < -0.14
        and bool(re.search(r"\d", s["text"]))
        for s in non_blank
    )


def _has_flattened_superscript(spans, text, ranges):
    unmarked = _unmarked_superscript_digits(spans)
    if not unmarked:
        return False
    captured = sum(len(re.findall(r"\^\{[^}]*\d[^}]*\}", text[a:b])) for a, b in ranges)
    return unmarked > captured


def _leading_note(line, spans, originals):
    """Verify a single printed raised digit at the start of a longer PDF line."""
    if not line.text.startswith("\x04") or len(spans) < 2:
        return None
    source = originals.get((line.block, line.index))
    if not source or source.get("dir") != (1, 0):
        return None
    original = source["spans"]
    mark, following = spans[:2]
    boxes = [span["bbox"] for span in spans[1:]]
    rebuilt_spans = None
    if following["text"][:1].isspace() and "chars" in following:
        # An inferred space can share the raised marker's baseline, even
        # when MuPDF has attached it to the following word's span.
        ink = [(s, c) for s in spans[1:] for c in s["chars"] if not c["c"].isspace()]
        if not ink:
            return None
        first, glyph = ink[0]
        shifted = abs(glyph["origin"][1] - following["origin"][1]) > 0.05
        following = dict(first, origin=glyph["origin"], bbox=glyph["bbox"])
        boxes = [c["bbox"] for _, c in ink]
        if shifted:
            rebuilt_spans = []
            for s in spans[1:]:
                if s is first:
                    chars = [c for c in s["chars"] if not c["c"].isspace()]
                    rebuilt_spans.append(
                        dict(
                            s,
                            text=s["text"].lstrip(),
                            origin=glyph["origin"],
                            bbox=(
                                min(c["bbox"][0] for c in chars),
                                min(c["bbox"][1] for c in chars),
                                max(c["bbox"][2] for c in chars),
                                max(c["bbox"][3] for c in chars),
                            ),
                        )
                    )
                elif rebuilt_spans or s["text"].strip():
                    rebuilt_spans.append(s)
    if (
        len(original) != len(spans)
        or original[0]["text"] != "\x04"
        or not re.fullmatch("[0-9]", mark["text"])
        or any(a["text"] != b["text"] for a, b in zip(original[1:], spans[1:], strict=True))
        or mark["bbox"] != original[0]["bbox"]
        or mark["size"] > 0.8 * following["size"]
        or not 0.15 * following["size"] < following["origin"][1] - mark["origin"][1] < 0.8 * following["size"]
        or abs(following["bbox"][0] - mark["bbox"][2]) > 0.6 * following["size"]
    ):
        return None
    if rebuilt_spans is not None:
        if line.math or line.cmex_display or any(
            s["font"].rsplit("+", 1)[-1] == "txexs"
            or CMEX_FONT.search(s["font"])
            or (TRUNCATED.search(s["text"]) and NEW_TX.search(s["font"]))
            for s in rebuilt_spans
        ):
            return None
        has_inline_math = any(
            INLINE_MATH_FONT.search(s["font"].rsplit("+", 1)[-1])
            or (
                not CJK.search(s["text"])
                and INLINE_MATH_SYMBOL.search(s["text"])
                and not re.search(r"[A-Za-z]{3,}", s["text"])
            )
            for s in rebuilt_spans
        )
        if has_inline_math:
            has_bracket_pair = any("[" in s["text"] for s in rebuilt_spans) and any(
                "]" in s["text"] for s in rebuilt_spans
            )
            tail, ranges = inline_math_line(rebuilt_spans, has_bracket_pair)
            ranges = tuple(ranges)
        elif line.ranges:
            return None
        else:
            tail = line.text[1:].lstrip()
            ranges = ()
        if not tail or _has_flattened_superscript(rebuilt_spans, tail, ranges):
            return None
    else:
        tail = line.text[1:].lstrip()
        cut = len(line.text) - len(tail)
        if not tail or any(a < cut for a, _ in line.ranges):
            return None
        ranges = tuple((a - cut, b - cut) for a, b in line.ranges)
        if _has_flattened_superscript(spans[1:], tail, ranges):
            return None
    body = replace(
        line,
        text=tail,
        x=boxes[0][0],
        y=min(b[1] for b in boxes),
        right=max(b[2] for b in boxes),
        bottom=max(b[3] for b in boxes),
        ranges=ranges,
    )
    return body, mark


def _left_neighbors(rows, left, body, *, skip=-1):
    """The base can be taller than the prose or painted after the raised digit."""
    return [
        j
        for j, prev in enumerate(rows)
        if j != skip
        and prev is not None
        and prev.x < left
        and abs(prev.right - left) < 0.5 * body.size
        and max(prev.y, body.y) < min(prev.bottom, body.bottom)
        and min(abs(prev.y - body.y), abs(prev.bottom - body.bottom)) < 0.35 * body.size
    ]


def _power_base(line):
    return (
        line.math
        or (line.ranges and line.ranges[-1][1] == len(line.text))
        or re.fullmatch(r"[A-Za-zα-ωΑ-Ω]|\d+(?:\.\d+)?", line.text)
        or re.search(r"(?:\b(?:10|mm|cm|km|m|sin|cos|tan)|[)\]}])$", line.text)
    )


def repair_note_markers(page, rows, *, trace=None, clean_bell=False, data=None):
    """Keep source lines intact. Recover only raised note digits with matching geometry."""
    if not any("\x04" in line.text or clean_bell and "\x07" in line.text for line in rows) or page.rotation:
        return rows

    # Only damaged lines with a gap need character-level geometry.
    kind = "rawdict" if any(line.text.startswith("\x04 ") for line in rows) else "dict"
    printed = page.get_text(kind, flags=FLAGS | pdf.TEXT_IGNORE_ACTUALTEXT)
    alternatives = [row for block in printed["blocks"] for row in block.get("lines", ())]
    originals = None
    rows = list(rows)
    attached = {}
    for i, line in enumerate(rows):
        if "\x04" not in line.text and not (clean_bell and "\x07" in line.text):
            continue
        suffix, orig_right = attached.get(i, ("", line.right))
        base_line = replace(line, text=line.text[: -len(suffix)], right=orig_right) if suffix else line
        spans = _matching_line(alternatives, base_line)
        if not spans:
            continue
        value = " ".join("".join(s["text"] for s in spans).split())
        if (
            clean_bell
            and "\x07" in base_line.text
            and "".join(base_line.text.replace("\x07", "").split()) == "".join(value.split())
        ):
            rows[i] = replace(
                base_line,
                text=value + suffix,
                right=max(base_line.right, line.right),
                ranges=(),
            )
            if trace is not None:
                trace.merge(rows[i], (line,), "note-marker")
            continue
        separate = re.fullmatch(r"\x04(?:,\s*\d+)*", base_line.text)
        if separate:
            body = rows[i + 1] if i + 1 < len(rows) else None
            if (
                not body
                or not re.fullmatch(r"[0-9]+(?:,\s*[0-9]+)*", value)
                or base_line.size > 0.8 * body.size
                or abs(body.y - base_line.y) > 0.35 * body.size
                or abs(body.x - base_line.right) > 0.6 * body.size
            ):
                continue
            left, right = base_line.x, base_line.right
        else:
            if originals is None:
                source = data if data is not None else page.get_text("dict", flags=FLAGS)
                originals = {
                    (block["number"], j): row
                    for block in source["blocks"]
                    for j, row in enumerate(block.get("lines", ()))
                }
            parsed = _leading_note(base_line, spans, originals)
            if not parsed:
                continue
            body, mark = parsed
            value = mark["text"]
            left, _, right, _ = mark["bbox"]

        owners = _left_neighbors(rows, left, body, skip=i)
        if len(owners) > 1:
            continue
        rule = "note-marker"
        marker = value.translate(SUPERSCRIPT)
        if owners:
            (j,) = owners
            target = rows[j]
            if _power_base(target):
                rule = "superscript"
            prev_suffix, prev_right = attached.get(j, ("", target.right))
            attached[j] = (prev_suffix + marker, prev_right)
            rows[j] = replace(target, text=target.text + marker, right=max(target.right, right))
            if separate:
                rows[i] = None
            elif suffix:
                rows[i] = replace(body, text=body.text + suffix, right=max(body.right, line.right))
            else:
                rows[i] = body
        else:
            if not separate and (
                body.math
                or body.text[:1].isdigit()
                or not re.search(r"[A-Za-z]{3}|[ぁ-ヺ一-鿿]{2}", body.text)
            ):
                continue
            target = body
            shift = len(marker) + 1
            joined = replace(
                body,
                text=marker + " " + body.text + suffix,
                x=left,
                right=max(body.right, line.right) if suffix else body.right,
                ranges=tuple((a + shift, b + shift) for a, b in body.ranges),
            )
            if separate:
                rows[i] = None
                rows[i + 1] = joined
            else:
                rows[i] = joined
        if trace is not None:
            trace.marker(target, line, marker, prepend=not owners, body=None if separate else body, rule=rule)
    return [line for line in rows if line is not None]


def assemble_paragraphs(page, rows, groups, toc, restore_formulas, *, trace=None, notes_prepared=False):
    """Group nonempty positioned lines using the formula reconstruction callback."""
    if not notes_prepared:
        rows = repair_note_markers(page, rows, trace=trace)
    sizes = Counter()
    for line in rows:
        sizes[line.size] += len(line.text)
    typical = sizes.most_common(1)[0][0]
    crop = page.cropbox
    body, strips = _separate_strips(rows, crop.width)
    ordered, margin = _columns(body, crop.width)
    if margin is not None:
        main = restore_formulas(page, [line for col, line in margin if col == 0], typical)
        side = restore_formulas(page, [line for col, line in margin if col == 3], typical)
        rows = main + side + strips
        order = article_order(page, rows, (main, side))
    else:
        restored = restore_formulas(page, rows, typical)
        # The callback returns the original list only for unchanged lines.
        # New text or coordinates require another column classification.
        if restored is rows:
            order = _article_order(page, body, strips, ordered=ordered)
        else:
            order = article_order(page, restored)
        rows = restored
    notes = {
        l.block for l in rows if l.y > crop.height * 0.65 and l.size < typical * 0.95 and NOTE.match(l.text)
    }
    order.sort(key=lambda pair: pair[1].block in notes)
    parsed_toc = toc_paragraphs(page, order, typical, notes)
    if parsed_toc is not None:
        parts, toc_groups, toc_meta = parsed_toc
        if groups is not None:
            groups.extend(toc_groups)
        if toc is not None:
            toc.update(toc_meta)
        return "\n\n".join(parts).replace("\u00ad", "")
    parts = []
    _collect_paragraphs(order, typical, notes, parts, groups)
    return "\n\n".join(parts).replace("\u00ad", "")
