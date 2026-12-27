"""Turn native PDF text into paragraphs. Keep physical page boundaries intact."""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, replace
from itertools import groupby, pairwise

import pymupdf as pdf

from ._spatial import row_index

FLAGS = pdf.TEXTFLAGS_DICT & ~(pdf.TEXT_PRESERVE_IMAGES | pdf.TEXT_PRESERVE_LIGATURES)
CJK = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff01-\uff60]")
NUMBER = re.compile(r"[-–—]?\s*\d{1,5}\s*[-–—]?")
NOTE = re.compile(
    r"^(?:\d{1,3}\s+\D|[∗*†‡]|E-?mail address|https?://doi\.org/|Received \d|Available online )",
    re.IGNORECASE,
)
SECTION = re.compile(r"^\d+(?:\.\d+)*\.?\s+\D")
BULLET = re.compile(r"^(?:[•▪●◦]|\d+[.)]|[a-z]\))\s+")
SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")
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


@dataclass
class Line:
    x: float
    y: float
    right: float
    bottom: float
    text: str
    size: float
    style: int
    block: int
    math: bool = False
    equation: bool = False
    index: int = 0
    expressions: tuple = ()
    ranges: tuple = ()
    large_operator: bool = False
    printed: bool = False
    standalone_fraction: bool = False
    equation_tag: str = ""
    joined_denominators: tuple = ()
    cmex_display: bool = False


from .paper_math import (
    CMEX_DISPLAY_GLYPHS,
    CMEX_FONT,
    EQUATION_NO,
    INLINE_MATH_FONT,
    INLINE_MATH_SYMBOL,
    MATH_FONT,
    NEW_TX,
    OPERATOR,
    RESULT,
    TRUNCATED,
    _decode_cmex,
    inline_math_line,
    math_text,
    tx_line,
)


def lines(page, heads, *, margin_blocks=None, data=None):
    if data is None:
        data = page.get_text("dict", flags=FLAGS)
    flipped = page.rotation == 180
    for block in data["blocks"]:
        _, y, _, bottom = upright(page, block["bbox"]) if flipped else block["bbox"]
        side = margin(y, bottom, data["height"])
        group = []
        for index, line in enumerate(block.get("lines", ())):
            spans = line["spans"]
            non_cmex_sizes = [
                s["size"] for s in spans if s["text"].strip() and not CMEX_FONT.search(s["font"])
            ]
            max_size = max(
                non_cmex_sizes, default=max((s["size"] for s in spans if s["text"].strip()), default=0)
            )
            has_bracket_pair = any("[" in s["text"] for s in spans) and any("]" in s["text"] for s in spans)
            cmex_display = any(
                CMEX_FONT.search(s["font"])
                and any(
                    ch in CMEX_DISPLAY_GLYPHS and not (has_bracket_pair and ch in "[]") for ch in s["text"]
                )
                for s in spans
            )
            pieces = []
            for s in spans:
                st = _decode_cmex(s["text"], has_bracket_pair) if CMEX_FONT.search(s["font"]) else s["text"]
                if s["flags"] & 1 and s["size"] < max_size * 0.86:
                    st = st.translate(SUPERSCRIPT)
                pieces.append(st)
            text = " ".join("".join(pieces).split())
            text = re.sub(r"/\s*∈", "∉", text)
            if not text:
                continue
            main = max(spans, key=lambda s: len(s["text"].strip()))
            # STIX is also used as a journal's body face. A sentence in
            # that face must not be collected as a multi-line equation.
            face = main["font"].rsplit("+", 1)[-1]
            prose = False
            if "stix" in face.casefold() and "math" not in face.casefold():
                # Count ordinary words around inline statistics, ignoring
                # multi-word functions such as “arg max” and “lim sup”.
                words = re.sub(r"\b(?:arg\s*(?:min|max)|lim\s*(?:sup|inf)|for all|sin|cos)\b", " ", text)
                prose = bool(
                    re.search(r"[A-Za-z]{3,}[\s,;:]+[A-Za-z]{2,}", words)
                    or re.search(r"\b[A-Za-z]{6,}\b", words)
                    and len(re.findall(r"[A-Za-z]{3,}", words)) >= 2
                )
            math = (
                not prose
                and bool(MATH_FONT.search(face))
                and not CJK.search(text)
                and not any(
                    re.search("[a-zA-Z]{3}", s["text"]) and not MATH_FONT.search(s["font"].rsplit("+", 1)[-1])
                    for s in spans
                )
            )
            if math:
                text = " ".join(math_text(spans).split())
                text = re.sub(r"/\s*∈", "∉", text)
            ranges = ()
            extended = any(s["font"].rsplit("+", 1)[-1] == "txexs" for s in spans)
            if extended or TRUNCATED.search(text) and any(NEW_TX.search(s["font"]) for s in spans):
                text, ranges = tx_line(spans)
            elif (
                not math
                and not cmex_display
                and any(
                    INLINE_MATH_FONT.search(s["font"].rsplit("+", 1)[-1])
                    or (
                        not CJK.search(s["text"])
                        and INLINE_MATH_SYMBOL.search(s["text"])
                        and not re.search(r"[A-Za-z]{3,}", s["text"])
                    )
                    for s in spans
                )
            ):
                text, ranges = inline_math_line(spans, has_bracket_pair)
            style = main["flags"] & 18
            if re.search(r"(?:-W[6-9]|Bold)$", main["font"]):
                style |= 16
            lx, ly, lr, lb = upright(page, line["bbox"], line) if flipped else line["bbox"]
            sz = round(main["size"], 1)
            if sz < 4.0 and len(text) <= 2 and (lr < page.rect.x0 + 4 or lx > page.rect.x1 - 4):
                continue
            group.append(
                Line(
                    lx,
                    ly,
                    lr,
                    lb,
                    text,
                    sz,
                    style,
                    block["number"],
                    math,
                    index=index,
                    ranges=ranges,
                    large_operator=extended and bool(re.search(r"[∑∏∫√]", text)),
                    cmex_display=cmex_display,
                )
            )
        # The reader API preserves offsets using running heads. Evidence
        # extraction supplies exact block IDs after checking changing numbers.
        if margin_blocks is not None:
            if block["number"] in margin_blocks:
                continue
        elif side:
            text = " ".join(l.text for l in group)
            if (side, _head_key(text)) in heads or NUMBER.fullmatch(text):
                continue
        yield from group


def combine_limits(rows):
    # PyMuPDF may put the lower bound and rest of the same sentence in a new block.
    out = []
    for line in rows:
        if (
            out
            and line.text.startswith("_{")
            and re.search(r"[∑∏∫]\^{[^}]+}$", out[-1].text)
            and abs(line.x - out[-1].right) < line.size
            and abs(line.y - out[-1].y) < line.size
        ):
            prev = out.pop()
            n = len(prev.text)
            ranges = prev.ranges
            tail = line.ranges
            if ranges and tail and tail[0][0] == 0:
                ranges = ranges[:-1] + ((ranges[-1][0], n + tail[0][1]),)
                tail = tail[1:]
            line = replace(
                prev,
                text=prev.text + line.text,
                right=max(prev.right, line.right),
                bottom=max(prev.bottom, line.bottom),
                ranges=ranges + tuple((a + n, b + n) for a, b in tail),
            )
        out.append(line)
    return out


def fraction_text(top, bottom):
    # Prefixes such as "p(x|y) =" can share a span with the numerator.
    prefix, sep, numerator = top.rpartition("=")
    numerator = numerator.strip()
    if re.fullmatch(r"[A-Za-z]\([^()]*\)|\d+", numerator) and re.fullmatch(r"[A-Za-z]\([^()]*\)|\d+", bottom):
        return top + "/" + bottom
    return (prefix + sep + " " if sep else "") + r"\frac{" + numerator + "}{" + bottom.strip() + "}"


def denominator_parts(rows, used, top, den, left, right):
    """Collect simple operands painted in a text font on the denominator baseline."""
    parts = [den]
    center = (den.y + den.bottom) / 2
    for row in rows:
        if row is top or row is den or row.x >= right or row.right <= left:
            continue
        if not den.y < (row.y + row.bottom) / 2 < den.bottom:
            continue
        if (
            row.math
            or id(row) in used
            or row.x < left - 1
            or row.right > right + 1
            or abs(row.size - den.size) > 0.15 * den.size
            or abs((row.y + row.bottom) / 2 - center) > 0.2 * den.size
        ):
            return
        parts.append(row)
    if len(parts) == 1:
        return
    parts.sort(key=lambda row: row.x)
    if any(a.right > b.x + 0.5 for a, b in pairwise(parts)):
        return
    text = "".join(p.text.replace(" ", "") for p in parts)
    if re.fullmatch(r"(?:\d+(?:\.\d+)?|[A-Za-z])(?:[+−-](?:\d+(?:\.\d+)?|[A-Za-z]))+", text):
        return text, parts


def restore_formulas(page, rows, em):
    """Restore separately painted formulas before detecting page columns."""
    formulas = [l for l in rows if l.math]
    if not formulas:
        return rows
    prose = [
        l
        for l in rows
        if not l.math
        and not EQUATION_NO.match(l.text)
        and (CJK.search(l.text) or re.search(r"[A-Za-z]{3}", l.text))
    ]
    used = set()
    replacements = {}
    chars = None
    # A fraction bar is stronger evidence than the text order, especially where
    # a denominator and the next inline expression share a PDF text block.
    bars = []
    if len(formulas) > 1:
        bars = [
            r
            for path in page.get_cdrawings()
            if (r := path["rect"])[3] - r[1] < em * 0.12 and em * 0.3 < r[2] - r[0] < em * 14
        ]
    fractions = {}
    fraction_rules = {}
    for x, y, right, _ in bars:
        top = next(
            (
                f
                for f in formulas
                if (
                    f.x < x + em * 0.4
                    and abs(f.right - right) < em * 0.5
                    or x <= f.x
                    and f.right <= right
                    and abs(f.x + f.right - x - right) < em * 0.5
                )
                and f.y < y
                and abs(f.bottom - y) < em * 0.9
            ),
            None,
        )
        bottom = next(
            (
                f
                for f in formulas
                if f is not top
                and x - em * 0.25 <= f.x
                and f.right <= right + em * 0.25
                and abs(f.y - y) < em * 0.45
                and f.bottom > y + em * 0.5
            ),
            None,
        )
        if top and bottom and "=" not in bottom.text:
            fractions[id(top)] = bottom
            fraction_rules[id(top)] = (x, right, y)
    # All four inline searches lie within the same open band. Index only
    # when repeated full scans would cost more than building the index.
    index = row_index(rows) if len(prose) * len(formulas) >= 1024 else None
    radius = 0.46 * em
    for host in prose:
        if id(host) in used:
            continue
        center = (host.y + host.bottom) / 2
        # When most lines overlap vertically (e.g. rotated text), a full
        # scan is cheaper than sorting a large candidate list for every host.
        positions = index.band(center, radius, len(rows) // 2) if index is not None else None
        if positions is None:
            band, candidates = rows, formulas
        else:
            band = [rows[i] for i in positions]
            candidates = [l for l in band if l.math]
        nearby = [
            l
            for l in candidates
            if id(l) not in used
            and abs((l.y + l.bottom) / 2 - center) < radius
            and host.x - 1.5 * em <= l.right
            and l.x <= host.right + 1.5 * em
            and (CJK.search(host.text) or l.x >= host.right - 1 or l.right <= host.x + 1)
        ]
        if not nearby:
            continue
        left = min(host.x, *(l.x for l in nearby))
        right = max(host.right, *(l.right for l in nearby))
        fragments = [
            l
            for l in band
            if not l.math
            and id(l) not in used
            and abs((l.y + l.bottom) / 2 - center) < 0.3 * em
            and left - em <= l.right
            and l.x <= right + em
        ]
        # A second expression can follow a very short fragment such as a comma.
        nearby.extend(
            l
            for l in candidates
            if l not in nearby
            and id(l) not in used
            and abs((l.y + l.bottom) / 2 - center) < radius
            and any(f.x <= l.x <= f.right for f in fragments)
        )
        while True:
            right = max(l.right for l in fragments + nearby)
            extra = [
                l
                for l in band
                if id(l) not in used
                and right - 0.1 * em <= l.x <= right + em
                and l.right > right
                and abs((l.y + l.bottom) / 2 - center) < 0.42 * em
            ]
            if not extra:
                break
            for l in extra:
                (nearby if l.math else fragments).append(l)
        pieces = []
        for l in nearby:
            if l.text in ("∑", "∏", "∫"):
                limit = next(
                    (
                        other
                        for other in formulas
                        if id(other) not in used
                        and other not in nearby
                        and other.size < l.size * 0.88
                        and l.x - em * 0.2 <= other.x <= l.right
                        and abs(other.y - l.bottom) < em * 0.65
                        and other.text.isalnum()
                    ),
                    None,
                )
                if limit:
                    pieces.append((l.x, l.text + "_" + limit.text))
                    used.add(id(limit))
                    continue
            den = fractions.get(id(l))
            if den and id(den) not in used:
                used.add(id(den))
                pieces.append((l.x, fraction_text(l.text, den.text)))
            else:
                pieces.append((l.x, l.text))
        for l in fragments:
            if CJK.search(l.text) and any(l.x < f.x < l.right for f in nearby):
                if chars is None:
                    chars = {
                        (b["number"], i): [c for s in line["spans"] for c in s["chars"]]
                        for b in page.get_text("rawdict", flags=FLAGS)["blocks"]
                        for i, line in enumerate(b.get("lines", ()))
                    }
                pieces.extend((c["bbox"][0], c["c"]) for c in chars[l.block, l.index])
            elif l.text.isdigit() and l.size < em * 0.8 and l.bottom < host.bottom - em * 0.15:
                pieces.append((l.x, l.text.translate(SUPERSCRIPT)))
            else:
                pieces.append((l.x, l.text))
        text = ("" if CJK.search(host.text) else " ").join(t for _, t in sorted(pieces))
        text = re.sub(r"(?<=[ぁ-鿿]) +| +(?=[ぁ-鿿])", "", text)
        used.update(map(id, fragments + nearby))
        expressions = tuple(t for _, t in sorted(pieces[: len(nearby)]))
        replacements[id(host)] = replace(
            host,
            x=left,
            right=right,
            text=text,
            math=True,
            expressions=expressions,
            ranges=(),
            cmex_display=host.cmex_display or any(l.cmex_display for l in nearby),
        )

    # Keep limits, denominators and equation numbers together as a single display.
    def horizontal(line):
        rule = fraction_rules.get(id(line))
        return (min(line.x, rule[0]), max(line.right, rule[1])) if rule else (line.x, line.right)

    rest = sorted([l for l in formulas if id(l) not in used], key=lambda l: l.y)
    tags = [l for l in rows if EQUATION_NO.match(l.text)] if rest else []
    start = 0
    for position, first in enumerate(rest):
        # Earlier items at exactly the same height are still eligible.
        if position and first.y > rest[position - 1].y:
            start = position
        if id(first) in used:
            continue
        group = [first]
        x, right = horizontal(first)
        bottom = first.bottom
        for pos in range(start, len(rest)):
            l = rest[pos]
            if id(l) in used or l is first:
                continue
            if l.y > bottom + 0.45 * em:
                break
            a, b = horizontal(l)
            if a <= right + 2 * em and b >= x - 2 * em:
                group.append(l)
                x, right = min(x, a), max(right, b)
                bottom = max(bottom, l.bottom)
        tops = [l for l in group if id(l) in fractions and fractions[id(l)] in group]
        denominator = {id(fractions[id(l)]) for l in tops}
        # Short operators and operands may use the body font. Only accept
        # neighbors aligned with a rule, never prose above or below the axis.
        has_result = False
        tag = ""

        def connects(term, top, tops=tops):
            _, end, axis = fraction_rules[id(top)]
            return (
                term.text in ("+", "-", "−", "×", "÷", "·", "=", "≈", "≤", "≥")
                and abs((term.y + term.bottom) / 2 - axis) < 0.45 * em
                and end - 1 <= term.x <= end + 1.5 * em
                and any(
                    term.right - 2 <= a <= term.right + 1.5 * em and abs(y - axis) < 0.3 * em
                    for a, _, y in (fraction_rules[id(t)] for t in tops if t is not top)
                )
            )

        for top in tops:
            left, end, axis = fraction_rules[id(top)]
            for term in rows:
                if term.math or id(term) in used or abs((term.y + term.bottom) / 2 - axis) >= 0.45 * em:
                    continue
                lhs = left - 1.5 * em <= term.right <= left + 1 and re.fullmatch(
                    r"[A-Za-z](?:\([A-Za-z0-9, ]{1,12}\))?\s*[=≈]", term.text
                )
                if term.text in ("=", "≈") and left - 1.5 * em <= term.right <= left + 1:
                    lhs = any(
                        0 <= term.x - t.right < em and abs((t.y + t.bottom) / 2 - axis) < 0.45 * em
                        for t in group
                    )
                rhs = end - 1 <= term.x <= end + 1.5 * em and RESULT.fullmatch(
                    re.sub(r"^[A-Za-z]\s*", "", term.text)
                )
                if lhs or rhs or connects(term, top):
                    group.append(term)
                    used.add(id(term))
                    if rhs:
                        has_result = True
                        if match := re.search(r"\((\d+(?:\.\d+)*)\)$", term.text):
                            tag = match[1]
                    x, right = min(x, term.x), max(right, term.right)
        linked = len(tops) > 1 and sum(any(connects(l, t) for l in group) for t in tops) == len(tops) - 1
        standalone = not linked and not any(OPERATOR.search(l.text) for l in group)
        if standalone and not denominator:
            continue
        printed = False
        joined = {}
        # The fraction rule belongs to the pair even with a left-hand side,
        # an equation number or a separately painted result on its baseline.
        for top in tops:
            left, end, axis = fraction_rules[id(top)]
            if standalone and (len(group) != 2 or x < left - 2 or right > end + 2):
                printed = True
            x, right = min(x, left), max(right, end)
            extra = denominator_parts(rows, used, top, fractions[id(top)], left, end)
            if extra:
                joined[id(top)], parts = extra
                used.update(map(id, parts))
                bottom = max(bottom, *(p.bottom for p in parts))
        for l in tags:
            if (
                id(l) not in used
                and right - 2 <= l.x
                and first.y - em * 0.3 <= l.y < bottom
                and l.x - right < page.rect.width * 0.42
            ):
                # A shared number belongs after the last term on this row.
                if has_result and any(
                    right <= other.x < l.x and first.y <= (other.y + other.bottom) / 2 <= bottom
                    for other in formulas
                    if id(other) not in used and other not in group
                ):
                    continue
                group.append(l)
                if tops:
                    tag = re.search(r"\d+(?:\.\d+)*", l.text)[0]
                right = max(right, l.right)
                break
        used.update(map(id, group))
        terms = []
        previous = None
        for l in sorted(group, key=lambda l: l.x):
            if id(l) in denominator:
                continue
            term = l.text
            if id(l) in fractions and id(fractions[id(l)]) in denominator:
                term = fraction_text(l.text, joined.get(id(l), fractions[id(l)].text))
            limit = re.fullmatch(r"([a-zA-Z])(?:\s+(∑))?", term)
            if (
                limit
                and previous
                and terms[-1].endswith("∑")
                and l.size < 0.86 * em
                and previous.right - em <= l.x <= previous.right
                and (l.bottom > previous.bottom + em * 0.4 or l.y > previous.y + em)
            ):
                terms[-1] += "_{" + limit[1] + "}" + (limit[2] or "")
            else:
                terms.append(term)
            previous = l
        replacements[id(first)] = replace(
            first,
            x=x,
            right=right,
            bottom=max(bottom, *(l.bottom for l in group)),
            text=" ".join(terms),
            equation=True,
            printed=printed,
            standalone_fraction=standalone and not printed,
            equation_tag=tag,
            joined_denominators=tuple((*fraction_rules[k], value) for k, value in joined.items()),
            ranges=(),
            cmex_display=any(l.cmex_display for l in group),
        )
    return [replacements.get(id(l), l) for l in rows if id(l) not in used or id(l) in replacements]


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


def margin_column_order(rows, width):
    """Separate narrow left/right margin-note columns from an asymmetric main body."""
    if sum(bool(re.search(r"(?:\s*[.．]){4,}|[…‥・･·]{4,}", l.text)) for l in rows) >= 3 or any(
        TOC_HEAD.fullmatch(l.text.strip()) for l in rows
    ):
        return None
    wide = [l for l in rows if l.right - l.x >= width * 0.42 and not l.equation]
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
    margins = []
    for side in ("left", "right"):
        if side == "right":
            cand = [
                l
                for l in rows
                if l.x >= body_right + gutter
                and l.right - l.x <= width * 0.25
                and not EQUATION_NO.match(l.text)
            ]
            if not cand:
                continue
            cand_edge = min(l.x for l in cand)
            cand_ids = {id(l) for l in cand}
            if any(
                id(l) not in cand_ids
                and l.right > cand_edge - gutter
                and l.x < cand_edge
                and any(m.y - 12 <= l.bottom and l.y <= m.bottom + 12 for m in cand)
                for l in rows
            ):
                continue
        else:
            cand = [
                l
                for l in rows
                if l.right <= body_left - gutter
                and l.right - l.x <= width * 0.25
                and not EQUATION_NO.match(l.text)
            ]
            if not cand:
                continue
            cand_edge = max(l.right for l in cand)
            cand_ids = {id(l) for l in cand}
            if any(
                id(l) not in cand_ids
                and l.x < cand_edge + gutter
                and l.right > cand_edge
                and any(m.y - 12 <= l.bottom and l.y <= m.bottom + 12 for m in cand)
                for l in rows
            ):
                continue
        if not any(body_top - 20 <= m.y <= body_bottom + 20 for m in cand):
            continue
        if side == "right" and all(parse_toc_folio(m.text) for m in cand):
            continue
        # Do not split the rightmost column of a wide table into margin notes:
        # require at least one margin candidate to sit beside a wide prose line.
        if not any(any(m.y - 20 <= w.bottom and w.y <= m.bottom + 20 for w in wide) for m in cand):
            continue
        margins.extend(cand)
    if not margins:
        return None
    margin_ids = {id(l) for l in margins}
    main_rows = [l for l in rows if id(l) not in margin_ids]
    return single_column(main_rows) + [(3, l) for _, l in single_column(margins)]


def article_order(page, rows, margin_split=None):
    width = page.cropbox.width
    strips = [l for l in rows if access_strip(l, width)]
    body = [l for l in rows if not access_strip(l, width)]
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
    ordered = column_order(body, width)
    if all(col == 0 for col, _ in ordered):
        asymmetric = margin_column_order(body, width)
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


def toc_paragraphs(page, order, typical, notes):
    """Detect printed table-of-contents spans and format only the TOC span."""
    if len(order) < 4:
        return None
    width = page.cropbox.width
    vrows = []
    for col, line in order:
        if (
            vrows
            and vrows[-1][0] == col
            and abs((line.y + line.bottom) / 2 - (vrows[-1][1][0].y + vrows[-1][1][0].bottom) / 2)
            <= typical * 0.65
        ):
            vrows[-1][1].append(line)
        else:
            vrows.append((col, [line]))
    for _, vr in vrows:
        vr.sort(key=lambda l: l.x)

    parsed = []
    candidates = []
    dotted_count = 0
    head_indices = []
    for idx, (col, vr) in enumerate(vrows):
        joined = " ".join(l.text for l in vr).strip()
        if not joined:
            parsed.append(None)
            continue
        is_head_row = TOC_HEAD.fullmatch(joined) and (
            len(vr) == 1 or max(b.x - a.right for a, b in pairwise(vr)) < typical * 2.0
        )
        if is_head_row:
            head_indices.append(idx)
            parsed.append({"kind": "head", "text": joined, "lines": vr, "col": col})
            continue
        last = vr[-1]
        folio = parse_toc_folio(last.text)
        entry = None
        if folio and len(vr) >= 2:
            title_cells = vr[:-1]
            prev = title_cells[-1]
            gap = last.x - prev.right
            title_text, has_leader = join_toc_cells(title_cells, typical)
            if has_leader or gap >= typical * 0.55:
                num_cells = sum(1 for c in title_cells if TOC_NUM_CELL.fullmatch(c.text.strip()))
                bad_table = num_cells >= 2 or (
                    num_cells == 1 and not re.fullmatch(r"\d+(?:\.\d+)*\.?", title_cells[0].text.strip())
                )
                if (
                    not bad_table
                    and len(TOC_WORDS.findall(title_text)) >= 2
                    and (last.right >= width * 0.45 or has_leader)
                ):
                    entry = {
                        "kind": "entry",
                        "title": title_text,
                        "folio_text": last.text.strip(),
                        "folio": folio,
                        "right": last.right,
                        "x": vr[0].x,
                        "y": vr[0].y,
                        "bottom": max(l.bottom for l in vr),
                        "style": vr[0].style,
                        "dotted": has_leader,
                        "lines": vr,
                        "col": col,
                    }
        if entry is None:
            m = TOC_INLINE.fullmatch(joined)
            if m:
                folio = parse_toc_folio(m[2])
                title_text, _ = strip_toc_leader(m[1])
                if folio and len(TOC_WORDS.findall(title_text)) >= 2:
                    entry = {
                        "kind": "entry",
                        "title": title_text,
                        "folio_text": m[2].strip(),
                        "folio": folio,
                        "right": last.right,
                        "x": vr[0].x,
                        "y": vr[0].y,
                        "bottom": max(l.bottom for l in vr),
                        "style": vr[0].style,
                        "dotted": True,
                        "lines": vr,
                        "col": col,
                    }
        if entry is not None:
            if entry["dotted"]:
                dotted_count += 1
            candidates.append((idx, col, round(entry["right"] / 4) * 4, entry["folio"], entry["dotted"]))
            parsed.append(entry)
        else:
            cleaned, _ = join_toc_cells(vr, typical)
            parsed.append(
                {
                    "kind": "other",
                    "text": cleaned,
                    "x": vr[0].x,
                    "y": vr[0].y,
                    "bottom": max(l.bottom for l in vr),
                    "size": vr[0].size,
                    "style": vr[0].style,
                    "lines": vr,
                    "col": col,
                }
                if cleaned
                else None
            )

    has_header = any(i < 6 for i in head_indices)
    if len(candidates) < (3 if has_header else 5):
        return None
    edge_counts = Counter((c[1], c[2]) for c in candidates)
    top_edges = {k for k, _ in edge_counts.most_common(2)}
    aligned = [
        c
        for c in candidates
        if any(c[1] == ec and abs(c[2] - ex) <= max(12, typical * 1.5) for ec, ex in top_edges)
    ]
    if len(aligned) < max(3 if has_header else 5, len(candidates) * 0.65):
        return None
    arabic = [c[3][1] for c in aligned if c[3][0] == "a"]
    roman = [c[3][1] for c in aligned if c[3][0] == "r"]
    # Reject year timelines (e.g. 1990..2025) and labeled tables on body pages without a TOC header or leaders.
    if not has_header and dotted_count < 2:
        if arabic and all(1800 <= v <= 2150 for v in arabic):
            return None
        doc_pages = len(page.parent) if getattr(page, "parent", None) is not None else 0
        if doc_pages and arabic and max(arabic) > doc_pages + 40:
            return None
        first_cand = min(c[0] for c in aligned)
        if any(
            parsed[k] and parsed[k]["kind"] == "other" and TOC_TABLE_CAPTION.match(parsed[k]["text"])
            for k in range(max(0, first_cand - 4), first_cand)
        ):
            return None
    non_empty = sum(1 for item in parsed if item is not None)
    if not has_header:
        if page.number >= 35 and dotted_count < 6:
            return None
        if dotted_count < 4 and len(aligned) < non_empty * 0.5:
            return None
    mono_ok = False
    for seq in (arabic, roman):
        if len(seq) >= 3:
            nondec = sum(a <= b for a, b in pairwise(seq))
            if nondec / (len(seq) - 1) >= 0.78 and len(set(seq)) >= 2:
                mono_ok = True
    if not (mono_ok or dotted_count >= 4 or (has_header and (dotted_count >= 2 or len(aligned) >= 3))):
        return None

    aligned_idx = {c[0] for c in aligned}
    first_aligned = min(aligned_idx)
    last_aligned = max(aligned_idx)

    def can_merge_wrap(idx):
        item = parsed[idx]
        nxt = parsed[idx + 1] if idx + 1 < len(parsed) else None
        if not (
            item and item["kind"] == "other" and nxt and nxt["kind"] == "entry" and (idx + 1) in aligned_idx
        ):
            return False
        if (
            nxt["col"] != item["col"]
            or TOC_PART.match(item["text"])
            or TOC_SECTION_START.match(nxt["title"])
            or abs(item["size"] - nxt["lines"][0].size) > typical * 0.15
            or item["style"] != nxt["style"]
            or not (0 < nxt["lines"][0].y - item["y"] < typical * 2.2)
            or nxt["x"] < item["x"] - typical * 0.5
        ):
            return False
        # Do not attach an author/subtitle line that sits closer to the previous entry than to the next.
        prev_item = parsed[idx - 1] if idx > 0 else None
        if prev_item and prev_item["kind"] == "entry" and (idx - 1) in aligned_idx:
            gap_above = item["y"] - prev_item["bottom"]
            gap_below = nxt["lines"][0].y - item["bottom"]
            if gap_below > gap_above + typical * 0.2:
                return False
        return True

    span_start = first_aligned
    if first_aligned > 0 and can_merge_wrap(first_aligned - 1):
        span_start = first_aligned - 1
    for h_idx in reversed(head_indices):
        if h_idx < span_start and span_start - h_idx <= 3:
            span_start = h_idx
            break
    span_end = last_aligned

    min_x = min(parsed[i]["x"] for i in aligned_idx)

    def toc_level(title, x, style):
        num = re.match(r"^(\d+(?:\.\d+){1,4})\.?\s", title)
        if num:
            return min(2, num[1].count("."))
        if TOC_MAJOR.match(title) or TOC_FRONT_BACK.match(title) or (style & 16):
            return 0
        if x <= min_x + typical * 0.7:
            return 0
        if x <= min_x + typical * 2.5:
            return 1
        return 2

    parts = []
    out_groups = []
    toc_meta = {}
    before_order = [(col, line) for col, vr in vrows[:span_start] for line in vr]
    if before_order:
        _collect_paragraphs(before_order, typical, notes, parts, out_groups)

    i = span_start
    while i <= span_end:
        item = parsed[i]
        if not item:
            i += 1
            continue
        if item["kind"] == "entry" and i in aligned_idx:
            text = item["title"] + " " + item["folio_text"]
            idx = len(parts)
            parts.append(text)
            out_groups.append(item["lines"])
            toc_meta[idx] = {
                "folio": item["folio_text"],
                "level": toc_level(item["title"], item["x"], item["style"]),
                "dotted": item["dotted"],
            }
            i += 1
            continue
        if i < span_end and can_merge_wrap(i):
            nxt = parsed[i + 1]
            merged_title = join_lines(item["text"], nxt["title"])
            text = merged_title + " " + nxt["folio_text"]
            idx = len(parts)
            parts.append(text)
            out_groups.append(item["lines"] + nxt["lines"])
            toc_meta[idx] = {
                "folio": nxt["folio_text"],
                "level": toc_level(merged_title, item["x"], item["style"]),
                "dotted": nxt["dotted"],
            }
            i += 2
            continue
        text = item["text"] if item["kind"] != "entry" else (item["title"] + " " + item["folio_text"])
        if text:
            parts.append(text)
            out_groups.append(item["lines"])
        i += 1

    after_order = [(col, line) for col, vr in vrows[span_end + 1 :] for line in vr]
    if after_order:
        _collect_paragraphs(after_order, typical, notes, parts, out_groups)
    return parts, out_groups, toc_meta


def paragraphs(page, heads, groups=None, toc=None, *, margin_blocks=None):
    return paragraphs_from_lines(
        page, lines(page, heads, margin_blocks=margin_blocks), groups, toc, margin_blocks=margin_blocks
    )


def paragraphs_from_lines(page, source_lines, groups=None, toc=None, *, margin_blocks=None):
    rows = combine_limits(source_lines)
    if not rows and margin_blocks is not None:
        return ""
    if not rows:
        # A slide or scan may contain nothing but a number or running title.
        return page.get_text("text", flags=FLAGS).strip()
    sizes = Counter()
    for line in rows:
        sizes[line.size] += len(line.text)
    typical = sizes.most_common(1)[0][0]
    crop = page.cropbox
    body_pre, strips_pre = [], []
    for line in rows:
        (strips_pre if access_strip(line, crop.width) else body_pre).append(line)
    pre_margin = (
        margin_column_order(body_pre, crop.width)
        if all(col == 0 for col, _ in column_order(body_pre, crop.width))
        else None
    )
    margin_split = None
    if pre_margin is not None:
        main_pre = restore_formulas(page, [l for col, l in pre_margin if col == 0], typical)
        side_pre = restore_formulas(page, [l for col, l in pre_margin if col == 3], typical)
        margin_split = (main_pre, side_pre)
        rows = main_pre + side_pre + strips_pre
    else:
        rows = restore_formulas(page, rows, typical)
    notes = {
        l.block for l in rows if l.y > crop.height * 0.65 and l.size < typical * 0.95 and NOTE.match(l.text)
    }
    order = article_order(page, rows, margin_split)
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
