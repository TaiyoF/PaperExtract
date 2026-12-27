"""A small fraction can put both operands within the host's inline search band."""

from collections import Counter
from dataclasses import replace
from itertools import permutations, product

import pymupdf as pdf
import pytest

from paperextract import READING_API, extract, formula_layout, reading
from paperextract.formula_layout import reconstruct


def _lines():
    return [
        reading.Line(40, 95, 108, 105, "The value of", 10, 0, 0),
        reading.Line(114, 94, 121, 99, "a", 5, 0, 1, math=True),
        reading.Line(114, 101, 121, 106, "b", 5, 0, 2, math=True),
    ]


@pytest.mark.parametrize("order", list(permutations(range(3))))
def test_small_inline_fraction_uses_each_source_once(order):
    lines = _lines()
    rows = [lines[i] for i in order]
    events = []
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_line((112, 100), (123, 100), width=0.4)
        (plain,) = reconstruct(page, rows, 10, display_rows=reading._display_rows)
        (traced,) = reconstruct(
            page, rows, 10, display_rows=reading._display_rows, on_merge=lambda *args: events.append(args)
        )
    assert traced == plain
    (event,) = events
    assert event[0] is traced and event[2] == "inline-formula"
    assert plain.text == r"The value of \frac{a}{b}"
    assert plain.expressions == (r"\frac{a}{b}",)
    assert list(map(id, event[1])) == list(map(id, lines))
    assert (plain.x, plain.y, plain.right, plain.bottom, plain.block) == (40, 95, 121, 105, 0)
    assert plain.math and not plain.equation and plain.ranges == ()
    assert lines == _lines()


@pytest.mark.parametrize("reverse", [False, True])
def test_multiple_fractions_keep_same_letters_in_prose_and_other_expressions(reverse):
    host, a, b = _lines()
    rows = [
        replace(host, text="Compare b with"),
        b,
        a,
        reading.Line(122, 95, 127, 105, "+", 10, 0, 3),
        replace(a, x=132, right=139, block=4, text="b"),
        replace(b, x=132, right=139, block=5),
        reading.Line(142, 95, 146, 105, "b", 10, 0, 6, math=True),
        reading.Line(150, 95, 155, 105, "b", 10, 0, 7),
    ]
    if reverse:
        rows.reverse()
    events = []
    with pdf.open() as doc:
        page = doc.new_page()
        for x in (112, 130):
            page.draw_line((x, 100), (x + 11, 100), width=0.4)
        (result,) = reading.restore_formulas(page, rows, 10, on_merge=lambda *event: events.append(event))
        assert [result] == reading.restore_formulas(page, rows, 10)
    assert result.text == r"Compare b with \frac{a}{b} + \frac{b}{b} b b"
    assert result.expressions == (r"\frac{a}{b}", r"\frac{b}{b}", "b")
    assert (result.x, result.right) == (40, 155)
    ((_, inputs, rule),) = events
    assert rule == "inline-formula"
    assert Counter(map(id, inputs)) == Counter(map(id, rows))


def test_equal_but_distinct_line_is_not_removed_with_the_denominator():
    host, a, b = _lines()
    other = replace(b)
    assert other == b and other is not b
    seen = []
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_line((112, 100), (123, 100))
        (result,) = reading.restore_formulas(
            page, [host, b, a, other], 10, on_merge=lambda _, inputs, rule: seen.extend(inputs)
        )
    assert result.expressions == (r"\frac{a}{b}", "b")
    assert result.text == r"The value of \frac{a}{b} b"
    assert Counter(map(id, seen)) == Counter(map(id, [host, a, b, other]))


def test_nearby_candidate_stays_when_operator_takes_a_limit_instead():
    host, a, b = _lines()
    total = replace(a, text="∑")
    limit = reading.Line(115, 105, 120, 110, "i", 3, 0, 3, math=True)
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_line((112, 100), (123, 100))
        (result,) = reading.restore_formulas(page, [host, b, total, limit], 10)
    assert result.expressions == ("b", "∑_i")


def test_distant_line_and_display_are_independent_of_the_inline_consumption():
    host, a, b = _lines()
    far = reading.Line(420, 95, 427, 105, "b", 10, 0, 3, math=True, ranges=((0, 1),))
    top = replace(a, y=194, bottom=199, block=4)
    bottom = replace(b, y=201, bottom=206, block=5)
    events = []
    with pdf.open() as doc:
        page = doc.new_page()
        for y in (100, 200):
            page.draw_line((112, y), (123, y), width=0.4)
        (expected,) = reading.restore_formulas(page, [bottom, top], 10)
        got = reading.restore_formulas(
            page, [b, host, a, far, bottom, top], 10, on_merge=lambda *args: events.append(args)
        )
    inline, kept, display = got
    assert inline.text == r"The value of \frac{a}{b}"
    assert display.text == r"\frac{a}{b}"
    assert kept is far and kept.ranges == ((0, 1),)
    assert display == expected and display.equation and display.standalone_fraction
    assert [event[2] for event in events] == ["inline-formula", "display-formula"]
    assert [set(map(id, event[1])) for event in events] == [{id(host), id(a), id(b)}, {id(top), id(bottom)}]


def test_indexed_fraction_search_agrees_with_full_scan():
    rows, built = [], []

    def index(lines):
        built.append(len(lines))
        return reading.row_index(lines)

    with pdf.open() as doc:
        page = doc.new_page()
        for i in range(24):
            dy = 24 * i
            page.draw_line((112, 100 + dy), (123, 100 + dy), width=0.4)
            for line in reversed(_lines()):
                rows.append(replace(line, block=i * 3 + line.block, y=line.y + dy, bottom=line.bottom + dy))
        actual = reconstruct(page, rows, 10, display_rows=reading._display_rows, row_index=index)
        assert actual == reconstruct(page, rows, 10, display_rows=reading._display_rows)
    assert built == [72]
    assert [(l.block, l.text) for l in actual] == [(i * 3, r"The value of \frac{a}{b}") for i in range(24)]


@pytest.mark.parametrize("spacing", [11, 13])
def test_two_adjacent_fractions_never_consume_each_others_lines(spacing):
    first = _lines()
    second = [
        replace(line, y=line.y + spacing, bottom=line.bottom + spacing, block=line.block + 3, text=text)
        for line, text in zip(first, ("and that of", "c", "d"), strict=True)
    ]
    if spacing == 11:
        # The next numerator also reaches the first bar's denominator window.
        second[1] = replace(second[1], y=104.25)
    with pdf.open() as doc:
        page = doc.new_page()
        for y in (100, 100 + spacing):
            page.draw_line((112, y), (123, y), width=0.4)
        # The upper denominator is close enough to the second bar to look like
        # a numerator. A PDF may paint any of these six marks first.
        events = []
        for rows in permutations(first + second):
            events.clear()
            result = reading.restore_formulas(page, rows, 10, on_merge=lambda *event: events.append(event))
            assert sorted((line.block, line.text) for line in result) == [
                (0, r"The value of \frac{a}{b}"),
                (3, r"and that of \frac{c}{d}"),
            ]
            assert sorted((out.block, [l.block for l in inputs]) for out, inputs, _ in events) == [
                (0, [0, 1, 2]),
                (3, [3, 4, 5]),
            ]


def _paper(reverse, spacing=None, *, lower_first=False, reverse_lower=False):
    with pdf.open() as doc:
        page = doc.new_page()
        pairs = [(100, "The value of", "a", "b", reverse)]
        if spacing is not None:
            pairs = [
                (100, "First value", "a", "b", reverse),
                (100 + spacing, "Next value", "1", "2", reverse_lower),
            ]
            if lower_first:
                pairs.reverse()
        for y, host, top, bottom, descending in pairs:
            page.insert_text((108 - pdf.get_text_length(host, fontsize=10), y + 3.88), host, fontsize=10)
            page.draw_line((112, y), (123, y), width=0.4)
            marks = [(y - 1.6, top), (y + 5.4, bottom)]
            for pos, ch in marks[::-1] if descending else marks:
                page.insert_text((116, pos), ch, fontname="symb", fontsize=5)
        start, count = (135, 3) if spacing is None else (155, 4)
        for i in range(count):
            page.insert_text((48, start + 15 * i), "Other source text in this document.", fontsize=10)
        return doc.tobytes()


@pytest.mark.parametrize("spacing", [11, 12, 13, 14])
@pytest.mark.parametrize("lower_first, reverse, reverse_lower", list(product([False, True], repeat=3)))
def test_pdf_adjacent_fractions_follow_their_bars_in_either_order(
    spacing, lower_first, reverse, reverse_lower
):
    data = _paper(reverse, spacing, lower_first=lower_first, reverse_lower=reverse_lower)
    pg = extract(data, profile="reading", trace=True).pages[0]
    first, second = r"First value \frac{a}{b}", "Next value 1/2"
    # MuPDF can put both lines into one text block. The reader joins such
    # lines with a space and separates distinct paragraphs with two LFs.
    same_block = any("First value" in b["text"] and "Next value" in b["text"] for b in pg.blocks)
    separator = " " if same_block else "\n\n"
    tail = " ".join(["Other source text in this document."] * 4)
    assert pg.text == first + separator + second + "\n\n" + tail
    assert pg.text == extract(data, profile="reading").pages[0].text
    sources = [
        (trace["original"][slice(*span["source"])], pg.text[slice(*span["output"])])
        for trace in (block["trace"] for block in pg.blocks)
        for span in trace["spans"]
        if span["rule"] == "inline-formula"
    ]
    assert sorted(sources) == sorted(
        [
            ("First value", first),
            ("a", first),
            ("b", first),
            ("Next value", second),
            ("1", second),
            ("2", second),
        ]
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_real_pdf_inline_fraction_is_not_repeated_in_body_or_trace(reverse):
    data = _paper(reverse)
    pg = extract(data, profile="reading", trace=True).pages[0]
    assert pg.text == extract(data, profile="reading").pages[0].text
    expression = r"The value of \frac{a}{b}"
    following = "Other source text in this document."
    assert pg.text == expression + "\n\n" + " ".join([following] * 3)
    symbols = ["b", "a"] if reverse else ["a", "b"]
    assert pg.raw_text == "\n".join(["The value of", *symbols, *([following] * 3), ""])
    assert pg.number == 1 and pg.method == "reading" and not pg.warnings
    inputs, following_ranges = [], []
    for block in pg.blocks:
        trace = block["trace"]
        for span in trace["spans"]:
            src = trace["original"][slice(*span["source"])]
            if span["rule"] == "inline-formula":
                assert span["output"] == [0, len(expression)]
                inputs.append(src)
            else:
                assert pg.text[slice(*span["output"])] == src == following
                following_ranges.append(span["output"])
    assert Counter(inputs) == Counter(["The value of", "a", "b"])
    start = len(expression) + 2
    assert following_ranges == [
        [x, x + len(following)] for x in (start + i * (len(following) + 1) for i in range(3))
    ]
    with pdf.open(stream=data, filetype="pdf") as doc:
        groups = []
        assert reading.paragraphs(doc[0], set(), groups) == pg.text
        assert groups[0][0].expressions == (r"\frac{a}{b}",)
        assert [l.text for l in groups[1]] == [following] * 3


def test_fraction_revision_is_distinct_from_the_reader_api():
    assert READING_API == 1
    assert getattr(formula_layout, "INLINE_FRACTIONS_VERSION", 1) == 2
