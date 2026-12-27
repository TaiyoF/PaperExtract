"""Reconstruct formula lines while keeping physical coordinates and source order."""

import re
from dataclasses import replace
from functools import cached_property
from math import inf
from typing import Any, NamedTuple

from .paper_math import CJK, EQUATION_NO, OPERATOR, RESULT, SUPERSCRIPT, denominator_parts, fraction_text
from .reading_order import FLAGS

# API 1: unmarked readers predate unique consumption (2) and wide pairs (3).
INLINE_FRACTIONS_VERSION = 3

EQUATION_TAG = re.compile(r"[(（](\d+(?:\.\d+)*)[)）]$")
_LIMIT_OPERATORS = ("∑", "∏", "∫")


def reconstruct(page, rows, em, *, display_rows, row_index=None, on_merge=None):
    """Combine nearby marks, using the supplied traversal for displayed math.

    The line objects belong to the calling reader. A page without formula marks
    returns the original list so paragraph assembly can reuse its column layout.
    For each first line, display_rows supplies a fresh iterable in vertical order,
    including earlier lines at the same height. Scanning stops below the display.
    An optional on_merge(result, inputs, rule) observes each reconstructed line.
    """
    math = [line for line in rows if line.math]
    if not math:
        return rows
    formulas = _Formulas(page, rows, math, em, on_merge)
    # Displays are built from the lines that inline expressions leave unused.
    restored = formulas.inline(row_index)
    restored.update(formulas.displays(display_rows))
    return [restored.get(id(l), l) for l in rows if id(l) not in formulas.used or id(l) in restored]


def _middle(line):
    return (line.y + line.bottom) / 2


def _within(line, start, end, gap=0):
    return start - gap <= line.x and line.right <= end + gap


def _overlaps(x, right, start, end, gap):
    return start - gap <= right and x <= end + gap


class _Fraction(NamedTuple):
    """Two formulas and the extent and height of the rule painted between them."""

    top: Any
    bottom: Any
    x: float
    right: float
    y: float

    def offset(self, line):
        return abs(_middle(line) - self.y)

    def leads_to(self, line, em):
        return self.right - 1 <= line.x <= self.right + 1.5 * em

    def centered_on(self, host, em):
        """A short numerator over a wider denominator within the same prose line."""
        top, bottom = self.top, self.bottom
        return (
            self.offset(host) < 0.2 * em
            and host.y <= _middle(top) < self.y < _middle(bottom) <= host.bottom
            and abs(top.bottom - self.y) < 0.3 * em
            and abs(bottom.y - self.y) < 0.3 * em
            and bottom.x < top.x < top.right < bottom.right
            and abs(top.x + top.right - self.x - self.right) < 0.5 * em
            and abs(bottom.x + bottom.right - self.x - self.right) < 0.5 * em
        )


class _Formulas:
    """Share the fraction pairs and consumed line identities across both passes on a page."""

    def __init__(self, page, rows, math, em, on_merge=None):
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
        self.on_merge = on_merge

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
                if f.y < y
                and abs(f.bottom - y) < em * 0.9
                and (
                    f.x < x + em * 0.4
                    and abs(f.right - right) < em * 0.5
                    or _within(f, x, right)
                    and abs(f.x + f.right - x - right) < em * 0.5
                )
            )
            # At tight spacing, the preceding denominator and the next
            # numerator can also fall in these windows.
            top = min(tops, key=lambda f: abs(f.bottom - y), default=None)
            if top is None:
                continue
            bottoms = [
                f
                for f in self.math
                if f is not top
                and abs(f.y - y) < em * 0.45
                and f.bottom > y + em * 0.5
                and _within(f, x, right, em * 0.25)
            ]
            if not bottoms:
                continue
            # If the edge and center both point to one row, a small offset
            # from the horizontal midpoint must not let a distant row win.
            edge = min(bottoms, key=lambda f: abs(f.y - y))
            center = min(bottoms, key=_middle)
            bottom = min(
                (edge, center),
                key=lambda f: (
                    abs(f.x + f.right - x - right) > 0.2 * em,
                    abs(f.y - y),
                    abs(_middle(f) - y),
                    abs(f.size - top.size),
                ),
            )
            if "=" not in bottom.text and not self._mixed_below(x, right, y, top, bottom):
                fractions[id(top)] = _Fraction(top, bottom, x, right, y)
        return fractions

    def _mixed_below(self, x, right, y, numerator, bottom):
        # MuPDF can fuse the lower operand with the prose on either side. If
        # that line already occupies the space under this bar, don't use a
        # symbol from below it. A second horizontal stroke is not evidence.
        if _middle(bottom) - y < 0.3 * self.em:
            return False

        def rank(upper, lower):
            # Use the same type height first, then the distance to the bar.
            mismatch = abs((lower - upper) - (numerator.bottom - numerator.y)) > 0.1 * numerator.size
            return mismatch, (upper + lower) / 2

        for line in self.texts:
            if not (
                line.x < (x + right) / 2 < line.right
                and (line.x < x or line.right > right)
                and line.y <= y < line.bottom
                and abs(_middle(line) - y) < 0.46 * self.em
                and line.bottom > bottom.y
            ):
                continue
            # A following numerator can also fuse with this line's prose.
            # Its line box overlaps a real denominator in that case. Use the
            # actual ink under the bar, not the height of the surrounding prose.
            ink = self._bar_ink(line, x, right)
            if ink is None:
                # A caller may supply only positioned rows, without a text layer.
                if bottom.bottom > line.bottom:
                    return True
                continue
            candidate = rank(bottom.y, bottom.bottom)
            if any(
                (top + low) / 2 > y + 0.1 * self.em and rank(top, low) <= candidate for top, low, _ in ink
            ):
                return True
        return False

    def _bar_ink(self, line, x, right):
        """Vertical extents and baselines of glyphs within the width of a bar."""
        if not hasattr(self.page, "get_text"):
            return None
        chars = self._characters.get((line.block, line.index), ())
        if not chars:
            return None
        ink = []
        for char in chars:
            left, top, end, low = char["bbox"]
            if char["c"].strip() and x <= (left + end) / 2 <= right:
                origin = char.get("origin")
                ink.append((top, low, origin[1] if origin else None))
        return ink

    def _unused(self, lines):
        # Stay lazy. Callers may use a line up while they are still reading the rest.
        return (l for l in lines if id(l) not in self.used)

    def _level(self, lines, y, reach):
        return [l for l in self._unused(lines) if abs(_middle(l) - y) < reach]

    def inline(self, row_index):
        """Put formulas back into the prose lines on which they are printed."""
        em = self.em
        prose = [
            l
            for l in self.texts
            if id(l) not in self.numbers and (CJK.search(l.text) or re.search(r"[A-Za-z]{3}", l.text))
        ]
        # Every inline search lies within the same open band. Index only
        # when repeated full scans would cost more than building the index.
        index = (
            row_index(self.rows) if row_index is not None and len(prose) * len(self.math) >= 1024 else None
        )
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
        inputs = fragments.copy() if self.on_merge is not None else None
        expressions = []
        terms = self._inline_order(host, nearby)
        for line in self._unused(terms):
            # Claim each independent term once. _expression claims its actual
            # denominator or limit, so it cannot also be emitted on its own.
            self.used.add(id(line))
            if inputs is not None:
                inputs.append(line)
            expressions.append((line.x, self._expression(line, terms, inputs)))
        pieces = expressions + [piece for l in fragments for piece in self._pieces(l, host, nearby)]
        text = ("" if CJK.search(host.text) else " ").join(t for _, t in sorted(pieces))
        self.used.update(map(id, fragments))
        result = replace(
            host,
            x=left,
            right=right,
            text=re.sub(r"(?<=[ぁ-鿿]) +| +(?=[ぁ-鿿])", "", text),
            math=True,
            expressions=tuple(t for _, t in sorted(expressions)),
            ranges=(),
            cmex_display=any(l.cmex_display for l in (host, *terms)),
        )
        if self.on_merge is not None:
            self.on_merge(result, inputs, "inline-formula")
        return result

    @cached_property
    def _by_denominator(self):
        """Preserve conflicting bar claims until the distances can be compared."""
        pairs = {}
        for rule in self.fractions.values():
            key = id(rule.bottom)
            pairs.setdefault(key, []).append(rule)
        return pairs

    def _single_numerator(self, pair, host):
        top = pair.top
        if top.text in _LIMIT_OPERATORS or id(top) in self.numbers or id(pair.bottom) in self.numbers:
            return False
        # Veto an incomplete numerator (including separately drawn exponents)
        # or a digit that could belong to other text above an underline.
        for other in self.rows:
            if other is host or other is top or other is pair.bottom:
                continue
            if (
                other.x < pair.right
                and other.right > pair.x
                and _middle(other) < pair.y
                and other.bottom > top.y - 0.25 * top.size
            ):
                if _middle(other) >= host.y or other.size < top.size:
                    return False
                # A previous prose line can contain a separately drawn part
                # of this numerator even when its own center lies above it.
                if not other.math and other.bottom > host.y:
                    ink = self._bar_ink(other, pair.x, pair.right)
                    if ink and any(
                        _middle(top) <= (y + low) / 2 < pair.y
                        or low - y < 0.85 * (top.bottom - top.y)
                        and low > top.y - 0.25 * top.size
                        for y, low, _ in ink
                    ):
                        return False
                    # Different point sizes move the glyph centers even when
                    # a split numerator was printed on a common baseline.
                    if ink:
                        original = self._bar_ink(top, pair.x, pair.right) or ()
                        baselines = {base for _, _, base in original if base is not None and base < pair.y}
                        if any(
                            base is not None and base < pair.y and abs(base - ref) <= 0.1 * top.size
                            for _, _, base in ink
                            for ref in baselines
                        ):
                            return False
            if (
                not other.math
                and abs(_middle(other) - _middle(top)) < 0.3 * min(other.size, top.size)
                and _overlaps(other.x, other.right, top.x, top.right, 0.5 * self.em)
            ):
                return False
        return True

    def _inline_order(self, host, nearby):
        """Resolve in-band fractions top down before their denominators, even in reverse PDF order."""
        if not self.fractions:
            return nearby
        band = set(map(id, nearby))
        # Search is complete. Only bring in the already paired upper line,
        # never extend the search from it to neighboring prose or displays.
        missing = []
        for line in nearby:
            candidates = [
                pair for pair in self._by_denominator.get(id(line), ()) if pair.centered_on(host, self.em)
            ]
            if len(candidates) != 1:
                continue
            pair = candidates[0]
            if id(pair.top) in band or id(pair.top) in self.used:
                continue
            # A spurious underline can nominate the following numerator as
            # its denominator. A closer (or tied) prior owner blocks recovery.
            if any(
                id(other.top) not in self.used
                and id(other.top) not in self._by_denominator
                and abs(pair.top.y - other.y) <= abs(pair.top.bottom - pair.y)
                for other in self._by_denominator.get(id(pair.top), ())
            ):
                continue
            if self._single_numerator(pair, host):
                missing.append(pair.top)

        def priority(line):
            rule = self.fractions.get(id(line))
            return rule.y if rule and id(rule.bottom) in band else inf

        return sorted(nearby + missing, key=priority)

    def _expression(self, line, nearby, attached):
        """Attach the limit or denominator painted apart from an inline expression."""
        em = self.em
        if line.text in _LIMIT_OPERATORS:
            for l in self._unused(self.math):
                if (
                    l.size < line.size * 0.88
                    and line.x - em * 0.2 <= l.x <= line.right
                    and abs(l.y - line.bottom) < em * 0.65
                    and l.text.isalnum()
                    and l not in nearby
                ):
                    self.used.add(id(l))
                    if attached is not None:
                        attached.append(l)
                    return line.text + "_" + l.text
        rule = self.fractions.get(id(line))
        if rule and id(rule.bottom) not in self.used:
            self.used.add(id(rule.bottom))
            if attached is not None:
                attached.append(rule.bottom)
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

    def displays(self, display_rows):
        """Keep limits, denominators and equation numbers together as a single display."""
        rest = sorted(self._unused(self.math), key=lambda l: l.y)
        restored = {}
        for first, candidates in display_rows(rest):
            if id(first) in self.used:
                continue
            display = self._display(first, candidates)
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
        attached = [] if self.on_merge is not None else None
        for rule in rules:
            extra = denominator_parts(self.rows, self.used, rule.top, rule.bottom, rule.x, rule.right)
            if extra:
                joined[id(rule.top)], parts = extra
                self.used.update(map(id, parts))
                if attached is not None:
                    attached.extend(p for p in parts if p is not rule.bottom)
                bottom = max(bottom, *(p.bottom for p in parts))
        number = self._number(group, right, bottom, results)
        group += number
        self.used.update(map(id, group))
        # The number beside a fraction takes the place of one printed with its result.
        tags = [m[1] for l in results + number if rules and (m := EQUATION_TAG.search(l.text))]
        ordered = sorted(group, key=lambda l: l.x)
        result = replace(
            first,
            x=x,
            right=max(right, *(l.right for l in group)),
            bottom=max(bottom, *(l.bottom for l in group)),
            text=self._display_text(ordered, rules, joined),
            equation=True,
            printed=printed,
            standalone_fraction=standalone and not printed,
            equation_tag=tags[-1] if tags else "",
            joined_denominators=tuple((*self.fractions[key][2:], text) for key, text in joined.items()),
            ranges=(),
            cmex_display=any(l.cmex_display for l in group),
        )
        if self.on_merge is not None:
            self.on_merge(result, ordered + attached, "display-formula")
        return result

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
        for l in group:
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
