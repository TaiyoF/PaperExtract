"""Turn native PDF text into paragraphs. Keep physical page boundaries intact."""

import re
from collections import Counter
from dataclasses import dataclass, replace

from ._spatial import row_index
from .paper_math import (
    CJK,
    CMEX_DISPLAY_GLYPHS,
    CMEX_FONT,
    EQUATION_NO,
    INLINE_MATH_FONT,
    INLINE_MATH_SYMBOL,
    MATH_FONT,
    NEW_TX,
    OPERATOR,
    RESULT,
    SUPERSCRIPT,
    TRUNCATED,
    _decode_cmex,
    combine_limits,
    denominator_parts,
    fraction_text,
    inline_math_line,
    math_text,
    tx_line,
)
from .reading_order import (  # noqa: F401 - preserve existing imports from reading
    BULLET,
    COMPOUND,
    FLAGS,
    LEADER_ABBREV_TAIL,
    LEADER_ONLY,
    LEADER_TAIL,
    NOTE,
    SECTION,
    TOC_FOLIO,
    TOC_FRONT_BACK,
    TOC_HEAD,
    TOC_INLINE,
    TOC_LEADER_ANY,
    TOC_MAJOR,
    TOC_NUM_CELL,
    TOC_PART,
    TOC_SECTION_START,
    TOC_TABLE_CAPTION,
    TOC_WORDS,
    _collect_paragraphs,
    _hanging_indents,
    _head_key,
    access_strip,
    article_order,
    column_order,
    join_lines,
    join_toc_cells,
    margin,
    margin_column_order,
    parse_toc_folio,
    running_heads,
    single_column,
    strip_toc_leader,
    toc_paragraphs,
    upright,
)

NUMBER = re.compile(r"[-–—]?\s*\d{1,5}\s*[-–—]?")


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
