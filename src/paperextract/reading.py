"""Turn native PDF text into paragraphs. Keep physical page boundaries intact."""

import re
from dataclasses import dataclass, replace
from functools import cached_property
from typing import NamedTuple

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
    assemble_paragraphs,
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
EQUATION_TAG = re.compile(r"[(（](\d+(?:\.\d+)*)[)）]$")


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
    math = [line for line in rows if line.math]
    if not math:
        return rows
    formulas = _Formulas(page, rows, math, em)
    # Displays are built from the lines that inline expressions leave unused.
    restored = formulas.inline()
    restored.update(formulas.displays())
    return [restored.get(id(l), l) for l in rows if id(l) not in formulas.used or id(l) in restored]


def _middle(line):
    return (line.y + line.bottom) / 2


def _within(line, start, end, gap=0):
    return start - gap <= line.x and line.right <= end + gap


def _overlaps(x, right, start, end, gap):
    return start - gap <= right and x <= end + gap


class _Fraction(NamedTuple):
    """Two formulas and the extent and height of the rule painted between them."""

    top: Line
    bottom: Line
    x: float
    right: float
    y: float

    def offset(self, line):
        return abs(_middle(line) - self.y)

    def leads_to(self, line, em):
        return self.right - 1 <= line.x <= self.right + 1.5 * em


class _Formulas:
    """Share the fraction pairs and consumed line identities across both passes on a page."""

    def __init__(self, page, rows, math, em):
        self.page, self.rows, self.em = page, rows, em
        self.math = math
        self.texts, self.numbers = [], {}
        for line in rows:
            if not line.math:
                self.texts.append(line)
            if EQUATION_NO.match(line.text):
                self.numbers[id(line)] = line
        self.fractions = self._fractions() if len(self.math) > 1 else {}
        self.used = set()

    def _fractions(self):
        """Pair the formulas around each fraction bar. The numerator's id is the key."""
        # A fraction bar is stronger evidence than the text order, especially where
        # a denominator and the next inline expression share a PDF text block.
        em = self.em
        fractions = {}
        for path in self.page.get_cdrawings():
            x, y, right, end = path["rect"]
            if not (end - y < em * 0.12 and em * 0.3 < right - x < em * 14):
                continue
            tops = (
                f
                for f in self.math
                if (
                    f.x < x + em * 0.4
                    and abs(f.right - right) < em * 0.5
                    or _within(f, x, right)
                    and abs(f.x + f.right - x - right) < em * 0.5
                )
                and f.y < y
                and abs(f.bottom - y) < em * 0.9
            )
            top = next(tops, None)
            bottoms = (
                f
                for f in self.math
                if f is not top
                and _within(f, x, right, em * 0.25)
                and abs(f.y - y) < em * 0.45
                and f.bottom > y + em * 0.5
            )
            bottom = next(bottoms, None)
            if top and bottom and "=" not in bottom.text:
                fractions[id(top)] = _Fraction(top, bottom, x, right, y)
        return fractions

    def _unused(self, lines):
        # Stay lazy. Callers may use a line up while they are still reading the rest.
        return (l for l in lines if id(l) not in self.used)

    def _level(self, lines, y, reach):
        return [l for l in self._unused(lines) if abs(_middle(l) - y) < reach]

    def inline(self):
        """Put formulas back into the prose lines on which they are printed."""
        em = self.em
        prose = [
            l
            for l in self.texts
            if id(l) not in self.numbers and (CJK.search(l.text) or re.search(r"[A-Za-z]{3}", l.text))
        ]
        # Every inline search lies within the same open band. Index only
        # when repeated full scans would cost more than building the index.
        index = row_index(self.rows) if len(prose) * len(self.math) >= 1024 else None
        restored = {}
        for host in self._unused(prose):
            center = _middle(host)
            # When most lines overlap vertically (e.g. rotated text), a full
            # scan is cheaper than sorting a large candidate list for every host.
            positions = index.band(center, 0.46 * em, len(self.rows) // 2) if index is not None else None
            if positions is None:
                band, math = self.rows, self.math
            else:
                band = [self.rows[i] for i in positions]
                math = [l for l in band if l.math]
            math = self._level(math, center, 0.46 * em)
            nearby = [
                l
                for l in math
                if _overlaps(l.x, l.right, host.x, host.right, 1.5 * em)
                and (l.x >= host.right - 1 or l.right <= host.x + 1 or CJK.search(host.text))
            ]
            if nearby:
                restored[id(host)] = self._join(host, nearby, math, band)
        return restored

    def _join(self, host, nearby, math, band):
        """Join the host, the nearby formulas and whatever continues the same line."""
        em = self.em
        left = min(host.x, *(l.x for l in nearby))
        right = max(host.right, *(l.right for l in nearby))
        center = _middle(host)
        level = self._level(band, center, 0.42 * em)
        fragments = [
            l
            for l in level
            if not l.math and abs(_middle(l) - center) < 0.3 * em and _overlaps(l.x, l.right, left, right, em)
        ]
        # A second expression can follow a very short fragment such as a comma.
        nearby.extend(l for l in math if l not in nearby and any(f.x <= l.x <= f.right for f in fragments))
        extra = nearby
        while extra:
            right = max(l.right for l in fragments + nearby)
            extra = [l for l in level if right - 0.1 * em <= l.x <= right + em and l.right > right]
            for l in extra:
                (nearby if l.math else fragments).append(l)
        expressions = [(l.x, self._expression(l, nearby)) for l in nearby]
        pieces = expressions + [piece for l in fragments for piece in self._pieces(l, host, nearby)]
        text = ("" if CJK.search(host.text) else " ").join(t for _, t in sorted(pieces))
        self.used.update(map(id, fragments + nearby))
        return replace(
            host,
            x=left,
            right=right,
            text=re.sub(r"(?<=[ぁ-鿿]) +| +(?=[ぁ-鿿])", "", text),
            math=True,
            expressions=tuple(t for _, t in sorted(expressions)),
            ranges=(),
            cmex_display=any(l.cmex_display for l in (host, *nearby)),
        )

    def _expression(self, line, nearby):
        """Attach the limit or denominator painted apart from an inline expression."""
        em = self.em
        if line.text in ("∑", "∏", "∫"):
            for l in self._unused(self.math):
                if (
                    l.size < line.size * 0.88
                    and line.x - em * 0.2 <= l.x <= line.right
                    and abs(l.y - line.bottom) < em * 0.65
                    and l.text.isalnum()
                    and l not in nearby
                ):
                    self.used.add(id(l))
                    return line.text + "_" + l.text
        rule = self.fractions.get(id(line))
        if rule and id(rule.bottom) not in self.used:
            self.used.add(id(rule.bottom))
            return fraction_text(line.text, rule.bottom.text)
        return line.text

    def _pieces(self, line, host, nearby):
        """Position a text fragment, by character where an expression falls inside it."""
        em = self.em
        if CJK.search(line.text) and any(line.x < f.x < line.right for f in nearby):
            return [(c["bbox"][0], c["c"]) for c in self._characters[line.block, line.index]]
        if line.text.isdigit() and line.size < em * 0.8 and line.bottom < host.bottom - em * 0.15:
            return [(line.x, line.text.translate(SUPERSCRIPT))]
        return [(line.x, line.text)]

    @cached_property
    def _characters(self):
        return {
            (b["number"], i): [c for s in line["spans"] for c in s["chars"]]
            for b in self.page.get_text("rawdict", flags=FLAGS)["blocks"]
            for i, line in enumerate(b.get("lines", ()))
        }

    def displays(self):
        """Keep limits, denominators and equation numbers together as a single display."""
        rest = sorted(self._unused(self.math), key=lambda l: l.y)
        restored = {}
        start = 0
        for position, first in enumerate(rest):
            # Earlier items at exactly the same height are still eligible.
            if position and first.y > rest[position - 1].y:
                start = position
            if id(first) in self.used:
                continue
            display = self._display(first, (rest[i] for i in range(start, len(rest))))
            if display:
                restored[id(first)] = display
        return restored

    def _display(self, first, rest):
        """Build the display that starts with this line unless it is a lone symbol."""
        group, x, right, bottom = self._stack(first, rest)
        rules = [r for l in group if (r := self.fractions.get(id(l))) and r.bottom in group]
        results = self._add_terms(group, rules)
        linked = (
            len(rules) > 1
            and sum(any(self._connects(l, rule, rules) for l in group) for rule in rules) == len(rules) - 1
        )
        standalone = not linked and not any(OPERATOR.search(l.text) for l in group)
        if standalone and not rules:
            return None
        x = min(x, *(l.x for l in group))
        right = max(right, *(l.right for l in group))
        # The fraction rule belongs to the pair even with a left-hand side,
        # an equation number or a separately painted result on its baseline.
        printed = standalone and (
            len(group) != 2 or any(x < rule.x - 2 or right > rule.right + 2 for rule in rules)
        )
        joined = {}
        for rule in rules:
            extra = denominator_parts(self.rows, self.used, rule.top, rule.bottom, rule.x, rule.right)
            if extra:
                joined[id(rule.top)], parts = extra
                self.used.update(map(id, parts))
                bottom = max(bottom, *(p.bottom for p in parts))
        number = self._number(group, right, bottom, results)
        group += number
        self.used.update(map(id, group))
        # The number beside a fraction takes the place of one printed with its result.
        tags = [m[1] for l in results + number if rules and (m := EQUATION_TAG.search(l.text))]
        return replace(
            first,
            x=x,
            right=max(right, *(l.right for l in group)),
            bottom=max(bottom, *(l.bottom for l in group)),
            text=self._display_text(group, rules, joined),
            equation=True,
            printed=printed,
            standalone_fraction=standalone and not printed,
            equation_tag=tags[-1] if tags else "",
            joined_denominators=tuple((*self.fractions[key][2:], text) for key, text in joined.items()),
            ranges=(),
            cmex_display=any(l.cmex_display for l in group),
        )

    def _stack(self, first, rest):
        """Collect the lines of a display and the area they cover with their fraction rules."""

        def edges(line):
            rule = self.fractions.get(id(line), line)
            return min(line.x, rule.x), max(line.right, rule.right)

        em = self.em
        group = [first]
        x, right = edges(first)
        bottom = first.bottom
        for l in self._unused(rest):
            if l is first:
                continue
            if l.y > bottom + 0.45 * em:
                break
            a, b = edges(l)
            if _overlaps(a, b, x, right, 2 * em):
                group.append(l)
                x, right, bottom = min(x, a), max(right, b), max(bottom, l.bottom)
        return group, x, right, bottom

    def _add_terms(self, group, rules):
        """Add body-font terms beside the fraction rules. Return those that print a result."""
        # Short operators and operands may use the body font. Only accept
        # neighbors aligned with a rule, never prose above or below the axis.
        em = self.em
        results = []
        for rule in rules:
            for term in self._unused(self.texts):
                if rule.offset(term) >= 0.45 * em:
                    continue
                lhs = rule.x - 1.5 * em <= term.right <= rule.x + 1 and (
                    any(0 <= term.x - l.right < em and rule.offset(l) < 0.45 * em for l in group)
                    if term.text in ("=", "≈")
                    else re.fullmatch(r"[A-Za-z](?:\([A-Za-z0-9, ]{1,12}\))?\s*[=≈]", term.text)
                )
                rhs = rule.leads_to(term, em) and RESULT.fullmatch(re.sub(r"^[A-Za-z]\s*", "", term.text))
                if lhs or rhs or self._connects(term, rule, rules):
                    group.append(term)
                    self.used.add(id(term))
                if rhs:
                    results.append(term)
        return results

    def _connects(self, term, rule, rules):
        """Check for an operator on this rule's axis that is followed by another rule."""
        em = self.em
        return (
            term.text in ("+", "-", "−", "×", "÷", "·", "=", "≈", "≤", "≥")
            and rule.offset(term) < 0.45 * em
            and rule.leads_to(term, em)
            and any(
                term.right - 2 <= other.x <= term.right + 1.5 * em and abs(other.y - rule.y) < 0.3 * em
                for other in rules
                if other is not rule
            )
        )

    def _number(self, group, right, bottom, results):
        """List the equation number to the right of a display, if there is one."""
        first = group[0]
        for number in self._unused(self.numbers.values()):
            if not (
                right - 2 <= number.x
                and first.y - self.em * 0.3 <= number.y < bottom
                and number.x - right < self.page.rect.width * 0.42
            ):
                continue
            # A shared number belongs after the last term on this row.
            if results and any(
                right <= line.x < number.x and first.y <= _middle(line) <= bottom
                for line in self._unused(self.math)
                if line not in group
            ):
                continue
            return [number]
        return []

    def _display_text(self, group, rules, joined):
        """Read a display from left to right with its denominators and limits in place."""
        em = self.em
        denominators = {id(rule.bottom) for rule in rules}
        terms = []
        previous = None
        for l in sorted(group, key=lambda l: l.x):
            if id(l) in denominators:
                continue
            term = l.text
            rule = self.fractions.get(id(l))
            if rule and id(rule.bottom) in denominators:
                term = fraction_text(l.text, joined.get(id(l), rule.bottom.text))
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
        return " ".join(terms)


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
    return assemble_paragraphs(page, rows, groups, toc, restore_formulas)
