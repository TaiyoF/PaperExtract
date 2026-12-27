"""Optional provenance for the final page body. Keep scratch state on one page."""

import unicodedata
from bisect import bisect_left
from typing import NamedTuple

import pymupdf as pdf

from .reading_order import join_lines
from .tables import _EXPONENTS


class _Piece(NamedTuple):
    text: str
    sources: tuple[tuple[int, int | None], ...]  # PDF block and line, or a whole native block
    rule: str
    ranges: tuple = ()
    source_slice: slice | None = None


def _positions(text):
    # Reflow inserts/removes separators. Count ink in emission order, then
    # project back to actual Python string offsets, including interior spaces.
    return [i for i, c in enumerate(text) if not c.isspace() and c not in "\x00\u00ad"]


def _compact(text):
    return "".join(text[i] for i in _positions(text))


def _key(line):
    return line.block, line.index


def _line_ranges(text):
    start = 0
    result = []
    for line in text.split("\n"):
        result.append((start, start + len(line)))
        start += len(line) + 1
    return result


def _align(before, after):
    """Verify each emitted character in order, allowing only known edits.

    A link is a half-open source range. Inserted script delimiters have no
    independent glyph. A literal underscore or brace still consumes its glyph.
    """
    links, edits, stack = [], [], []
    i = j = 0
    while j < len(after):
        old = before[i : i + 1]
        new = after[j]
        if old == new:
            links.append((i, i + 1))
        elif after[j : j + 2] in ("^{", "_{"):
            stack.append((j, "math-superscript" if new == "^" else "math-subscript"))
            links.extend((None, None))
            j += 2
            continue
        elif new == "}" and stack:
            a, rule = stack.pop()
            edits.append((rule, a, j + 1))
            links.append(None)
            j += 1
            continue
        elif old and old.translate(_EXPONENTS) == new:
            links.append((i, i + 1))
            edits.append(("superscript", j, j + 1))
        elif "\ufb00" <= old <= "\ufb06" and after.startswith(unicodedata.normalize("NFKC", old), j):
            size = len(unicodedata.normalize("NFKC", old))
            links.extend([(i, i + 1)] * size)
            edits.append(("ligature", j, j + size))
            j += size - 1
        elif (before[i : i + 2], new) in (("/∈", "∉"), ("\u0338=", "≠")):
            links.append((i, i + 2))
            edits.append(("negation", j, j + 1))
            i += 1
        else:
            return [], []
        i += 1
        j += 1
    return (links, edits) if i == len(before) and not stack else ([], [])


class PageTrace:
    """Follow the actual rows through sorting and merging, never search for a quote by value."""

    def __init__(self):
        self.rows = {}
        self.pieces = []

    def line(self, line, rule):
        self.rows[_key(line)] = (_Piece(line.text, (_key(line),), rule, line.ranges),)

    def _pieces(self, rows):
        return tuple(p for row in rows for p in self.rows[_key(row)])

    def merge(self, result, rows, rule):
        parts = self._pieces(rows)
        if rule in ("display-formula", "limits") and _compact("".join(p.text for p in parts)) == _compact(
            result.text
        ):
            # Display terms in emission order, including a separate equation
            # number. Preserve each script's offsets within its own term.
            self.rows[_key(result)] = tuple(p._replace(rule=rule) for p in parts)
        else:
            sources = tuple(src for p in parts for src in p.sources)
            self.rows[_key(result)] = (_Piece(result.text, sources, rule, result.ranges),)

    def marker(self, target, line, value, *, prepend, body=None, rule="note-marker"):
        key = _key(line)
        marker = _Piece(value, (key,), rule)
        if body is not None:
            # One PDF line supplied both the marker and its following text.
            # Bound them separately before projecting the math offsets.
            existing = self.rows[key]
            index = next(
                i
                for i, p in enumerate(existing)
                if p.sources == (key,) and p.source_slice is None and p.rule not in ("note-marker", "superscript")
            )
            original = existing[index]
            marker = marker._replace(source_slice=slice(0, 1))
            updated = original._replace(text=body.text, ranges=body.ranges, source_slice=slice(1, None))
            self.rows[key] = (*existing[:index], updated, *existing[index + 1 :])
        parts = self.rows[_key(target)]
        self.rows[_key(target)] = (marker, *parts) if prepend else (*parts, marker)

    def row(self, line):
        self.pieces.extend(self.rows[_key(line)])

    def vertical(self, text, source):
        self.pieces.append(_Piece(text, (source,), "vertical"))

    def paragraphs(self, parts, groups, toc):
        for index, (part, group) in enumerate(zip(parts, groups)):
            pieces = list(self._pieces(group))
            if index not in toc:
                for i in range(1, len(pieces)):
                    prev, cur = pieces[i - 1], pieces[i]
                    if (
                        prev.text.endswith("-")
                        and join_lines(prev.text, cur.text) == prev.text[:-1] + cur.text
                    ):
                        pieces[i - 1] = prev._replace(text=prev.text[:-1], rule="dehyphenate")
            if _compact("".join(p.text for p in pieces)) == _compact(part):
                self.pieces.extend(pieces)
            else:
                # A removed TOC leader or repositioned statistic means
                # the paragraph is the verified unit, not the individual cells.
                sources = tuple(src for p in self._pieces(group) for src in p.sources)
                rule = "contents" if index in toc else "paragraph-join"
                self.pieces.append(_Piece(part, sources, rule))

    def finish(self, page, body, original, native, stacked):
        blocks = {b["number"]: b for b in page.blocks}
        originals = {}
        if original is not None:
            for b in original.get_text("blocks", flags=pdf.TEXTFLAGS_BLOCKS, sort=False):
                if b[6] == 0:
                    originals[b[5], tuple(b[:4])] = b[4]
        self.lines = {}
        for number, block in blocks.items():
            raw = block["text"] if original is None else originals.get((number, tuple(block["bbox"])))
            block["trace"] = {"original": raw, "spans": []}
            self.lines[number] = _line_ranges(raw) if raw is not None else []

        changes = []
        if page.method == "native":
            # Discard any partial reflow before a fallback. Both forms of the
            # stacked statistic have three non-space characters, in different order.
            self.pieces = [
                _Piece(text, ((b["number"], None),), "native") for b, text in body if not b["margin"]
            ]
            before = "".join(piece.text for piece in self.pieces)
            if before != native:
                ink = _positions(before)
                changes = [
                    (bisect_left(ink, m.start()), bisect_left(ink, m.end())) for m in stacked.finditer(before)
                ]

        expected = native if page.method == "native" else "".join(piece.text for piece in self.pieces)
        self.output = _positions(page.text)
        if _compact(expected) != _compact(page.text):
            # Do not attribute repeated text to another paragraph after an
            # unrecognized transformation.
            for block in blocks.values():
                if not block["margin"]:
                    block["trace"]["unmapped"] = True
            return
        offset = 0
        for piece in self.pieces:
            positions = _positions(piece.text)
            end = offset + len(positions)
            if positions:
                for number, index in piece.sources:
                    if number in blocks:
                        self._emit(blocks[number], index, piece, positions, offset, end, changes)
            offset = end

    def _emit(self, block, index, piece, positions, start, end, changes):
        evidence = block["trace"]
        original = evidence["original"]
        source = None
        if original is not None:
            if index is None:
                source = (0, len(original.rstrip("\n")))
            elif index < len(self.lines[block["number"]]):
                source = self.lines[block["number"]][index]
            if source is not None and piece.source_slice is not None:
                left, right = source
                a, b, _ = piece.source_slice.indices(right - left)
                source = (left + a, left + b) if a < b else None

        def emit(rule, a, b, origin=source):
            if a < b:
                evidence["spans"].append(
                    {
                        "rule": rule,
                        "source": list(origin) if origin is not None else None,
                        "output": [self.output[a], self.output[b - 1] + 1],
                    }
                )

        overlaps = [(a, b) for a, b in changes if a < end and b > start]
        emit(piece.rule, min([start] + [a for a, _ in overlaps]), max([end] + [b for _, b in overlaps]))
        links, edits = [], []
        if source is not None and len(piece.sources) == 1 and len(original) == len(block["text"]):
            left, right = source
            before = block["text"][left:right]
            refs = _positions(before)
            old = before.removesuffix("-") if piece.rule == "dehyphenate" else before
            links, edits = _align(_compact(old), _compact(piece.text))

        def span(a, b):
            hits = [pair for pair in links[a:b] if pair is not None]
            if hits:
                return left + refs[hits[0][0]], left + refs[hits[-1][1] - 1] + 1
            return source

        for a, b in piece.ranges:
            lo, hi = bisect_left(positions, a), bisect_left(positions, b)
            emit("math-range", start + lo, start + hi, span(lo, hi))
        for a, b in overlaps:
            emit("stacked-eta", a, b, span(max(start, a) - start, min(end, b) - start))
        for rule, a, b in edits:
            if not any(x <= start + a < y for x, y in overlaps):
                emit(rule, start + a, start + b, span(a, b))
        if links and block["text"] != original:
            for i, link in enumerate(links):
                if link is not None and not any(a <= start + i < b for a, b in overlaps):
                    a, b = span(i, i + 1)
                    if original[a:b] != block["text"][a:b]:
                        emit("glyph-map", start + i, start + i + 1, (a, b))
