"""Turn native PDF text into paragraphs. Keep physical page boundaries intact."""

import re
from dataclasses import dataclass
from functools import partial

from ._spatial import row_index
from .formula_layout import reconstruct
from .paper_math import (  # noqa: F401 - preserve existing imports from reading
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
    repair_note_markers,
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


def lines(page, heads, *, margin_blocks=None, data=None, trace=None):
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
            rule = "math-text" if math else "reading"
            ranges = ()
            extended = any(s["font"].rsplit("+", 1)[-1] == "txexs" for s in spans)
            if extended or TRUNCATED.search(text) and any(NEW_TX.search(s["font"]) for s in spans):
                text, ranges = tx_line(spans)
                rule = "tx-math"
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
                rule = "inline-math"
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
            if trace is not None:
                trace.line(group[-1], rule)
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


def _display_rows(ordered):
    """Start at the first row of each equal-height run, preserving ties."""
    start = 0
    for position, first in enumerate(ordered):
        if position and first.y > ordered[position - 1].y:
            start = position
        yield first, (ordered[i] for i in range(start, len(ordered)))


def restore_formulas(page, rows, em, *, on_merge=None):
    """Restore separately painted formulas before detecting page columns."""
    return reconstruct(page, rows, em, display_rows=_display_rows, row_index=row_index, on_merge=on_merge)


def paragraphs(page, heads, groups=None, toc=None, *, margin_blocks=None):
    return paragraphs_from_lines(
        page, lines(page, heads, margin_blocks=margin_blocks), groups, toc, margin_blocks=margin_blocks
    )


def paragraphs_from_lines(
    page, source_lines, groups=None, toc=None, *, margin_blocks=None, trace=None, notes_prepared=False
):
    on_merge = trace.merge if trace is not None else None
    rows = combine_limits(source_lines, on_merge=on_merge)
    if not rows and margin_blocks is not None:
        return ""
    if not rows:
        # A slide or scan may contain nothing but a number or running title.
        return page.get_text("text", flags=FLAGS).strip()
    restore = partial(restore_formulas, on_merge=on_merge) if on_merge is not None else restore_formulas
    return assemble_paragraphs(page, rows, groups, toc, restore, trace=trace, notes_prepared=notes_prepared)
