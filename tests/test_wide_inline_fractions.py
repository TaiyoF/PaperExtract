"""A wide inline denominator may reach the prose even when its short numerator does not."""

from collections import Counter
from dataclasses import replace

import pymupdf as pdf
import pytest

from paperextract import extract, reading


def _paper(denominator, *, reverse=False, second=False, rise=1.6, size=5, bar=True):
    with pdf.open() as doc:
        page = doc.new_page()
        host = "Compare with" if second else "The value of"
        page.insert_text((108 - pdf.get_text_length(host, fontsize=10), 103.88), host, fontsize=10)
        if second:
            page.draw_line((112, 100), (123, 100), width=0.4)
            page.insert_text((116, 98.4), "a", fontname="symb", fontsize=5)
            page.insert_text((116, 105.4), "b", fontname="symb", fontsize=5)
        x = 132 if second else 112
        width = pdf.get_text_length(denominator, fontname="symb", fontsize=5)
        top_width = pdf.get_text_length("1", fontname="symb", fontsize=size)
        if bar:
            page.draw_line((x, 100), (x + width + 2, 100), width=0.4)
        marks = [(x + 1 + (width - top_width) / 2, 100 - rise, "1", size), (x + 1, 105.4, denominator, 5)]
        for left, y, text, points in marks[::-1] if reverse else marks:
            page.insert_text((left, y), text, fontname="symb", fontsize=points)
        if second:
            page.insert_text((123.5, 103.88), "+", fontsize=10)
        for i in range(3):
            page.insert_text((48, 135 + 15 * i), "Other source text in this document.", fontsize=10)
        return doc.tobytes()


def _check(data, expected, expressions, sources):
    pg = extract(data, profile="reading", trace=True).pages[0]
    assert pg.text == expected + "\n\n" + " ".join(["Other source text in this document."] * 3)
    assert pg.text == extract(data, profile="reading").pages[0].text
    assert pg.method == "reading" and not pg.warnings
    with pdf.open(stream=data, filetype="pdf") as doc:
        groups = []
        assert reading.paragraphs(doc[0], set(), groups) == pg.text
        assert pg.raw_text == doc[0].get_text()
        positioned = [l for l in reading.lines(doc[0], set()) if l.y < 120]
        (line,) = groups[0]
        assert line.expressions == expressions and line.ranges == ()
        assert (line.x, line.right) == (min(l.x for l in positioned), max(l.right for l in positioned))
        host = next(l for l in positioned if l.text in ("The value of", "Compare with"))
        assert (line.y, line.bottom, line.block, line.index) == (host.y, host.bottom, host.block, host.index)
    actual = []
    for block in pg.blocks:
        trace = block["trace"]
        assert not trace.get("unmapped")
        for span in trace["spans"]:
            if span["rule"] == "inline-formula":
                assert span["output"] == [0, len(expected)]
                actual.append(trace["original"][slice(*span["source"])])
    assert Counter(actual) == Counter(sources)


@pytest.mark.parametrize("n", range(8, 15))
@pytest.mark.parametrize("reverse", [False, True])
def test_centered_numerator_across_horizontal_search_boundary(n, reverse):
    digits = "12345678912345"[:n]
    _check(
        _paper(digits, reverse=reverse),
        "The value of 1/" + digits,
        ("1/" + digits,),
        ["The value of", "1", digits],
    )


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    ("denominator", "rise", "size"),
    [
        ("a+b+c+d+e", 1.6, 5),
        ("x+y+z", 3.1, 5),
        ("x+y+z", 2.5, 7),
    ],
)
def test_short_numerator_with_a_wider_expression(denominator, rise, size, reverse):
    data = _paper(denominator, rise=rise, size=size, reverse=reverse)
    expr = r"\frac{1}{" + denominator + "}"
    _check(data, "The value of " + expr, (expr,), ["The value of", "1", denominator])


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(("denominator", "rise"), [("x+y+z", 1.6), ("123", 2.5)])
def test_wide_fraction_after_an_operator(denominator, rise, reverse):
    data = _paper(denominator, reverse=reverse, second=True, rise=rise)
    first = r"\frac{a}{b}"
    second = "1/123" if denominator == "123" else r"\frac{1}{x+y+z}"
    _check(
        data,
        f"Compare with {first} + {second}",
        (first, second),
        ["Compare with", "a", "b", "+", "1", denominator],
    )


def _lines():
    return (
        reading.Line(40, 93, 108, 107, "The value of", 10, 0, 0),
        reading.Line(125, 93.5, 127.5, 99.5, "1", 5, 0, 1, math=True),
        reading.Line(113, 100.5, 139.5, 106.5, "x+y+z", 5, 0, 2, math=True),
    )


@pytest.mark.parametrize("case", ["no-bar", "different-line", "bar-above-host", "offset-bar", "no-pair"])
def test_nearby_denominator_is_not_enough_to_absorb_another_line(case):
    host, top, bottom = _lines()
    y = 100
    if case == "different-line":
        top = replace(top, y=87, bottom=94)
    if case == "bar-above-host":
        host = replace(host, y=97, bottom=111)
    if case == "offset-bar":
        y = 98
    if case == "no-pair":
        top = replace(top, x=159, right=161.5)
    seen = []
    with pdf.open() as doc:
        page = doc.new_page()
        if case != "no-bar":
            page.draw_line((112, y), (140.5, y), width=0.4)
        body, outside = reading.restore_formulas(
            page, [host, top, bottom], 10, on_merge=lambda _, rows, rule: seen.extend(rows)
        )
    assert outside is top
    assert body.text == "The value of x+y+z"
    assert list(map(id, seen)) == [id(host), id(bottom)]


def test_unrelated_prose_and_display_keep_their_own_geometry():
    host, top, bottom = _lines()
    other = reading.Line(170, 95, 260, 105, "The value of 1", 10, 0, 3, ranges=((13, 14),))
    upper = replace(top, y=193.5, bottom=199.5, block=4)
    lower = replace(bottom, y=200.5, bottom=206.5, block=5)
    with pdf.open() as doc:
        page = doc.new_page()
        for y in (100, 200):
            page.draw_line((112, y), (140.5, y), width=0.4)
        (expected,) = reading.restore_formulas(page, [upper, lower], 10)
        body, kept, display = reading.restore_formulas(page, [host, bottom, top, other, upper, lower], 10)
    assert body.text == r"The value of \frac{1}{x+y+z}"
    assert kept is other and kept.ranges == ((13, 14),)
    assert display == expected and display.equation and display.text == r"\frac{1}{x+y+z}"


@pytest.mark.parametrize("left, right, expected", [(78, 124, "Reference 1"), (128, 165, "1 Reference")])
def test_underline_does_not_take_a_digit_from_adjacent_upper_prose(left, right, expected):
    host, digit, lower = _lines()
    note = reading.Line(left, digit.y, right, digit.bottom, "Reference", 5, 0, 3)
    events = []
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_line((112, 100), (140.5, 100), width=0.4)
        body, upper = reading.restore_formulas(
            page, [host, digit, lower, note], 10, on_merge=lambda *args: events.append(args)
        )
    assert body.text == "The value of x+y+z" and upper.text == expected
    assert [[l.block for l in inputs] for _, inputs, _ in events] == [[0, 2], [3, 1]]


def test_recovery_cannot_pull_in_an_unrelated_operator_limit():
    host, top, bottom = _lines()
    operator = replace(top, text="∑")
    limit = reading.Line(126, 105, 127, 110, "i", 3, 0, 5, math=True)
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_line((112, 100), (140.5, 100), width=0.4)
        rows = reading.restore_formulas(page, [host, operator, bottom, limit], 10)
    assert [r.text for r in rows] == ["The value of x+y+z", "∑", "i"]
    assert rows[1].equation and rows[1].block == operator.block and rows[2] is limit


@pytest.mark.parametrize("inline", [False, True])
def test_a_rule_below_the_denominator_does_not_invalidate_a_fraction(inline):
    host, top, bottom = _lines()
    top = replace(top, x=119, right=123, y=92, bottom=99, text="a")
    bottom = replace(bottom, x=119, right=123, y=102, bottom=112, text="b")
    rows = [host, top, bottom] if inline else [top, bottom]
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_line((112, 100), (130, 100))
        (original,) = reading.restore_formulas(page, rows, 10)
        assert original.text == ("The value of " if inline else "") + r"\frac{a}{b}"
        page.draw_line((112, 112.5), (130, 112.5))
        assert reading.restore_formulas(page, rows, 10) == [original]


@pytest.mark.parametrize("inline", [False, True])
@pytest.mark.parametrize("denominator", ["b", "y+z", "123"])
def test_pdf_stroke_order_preserves_fraction_text_sources_and_geometry(inline, denominator):
    def rendered(bars):
        with pdf.open() as doc:
            page = doc.new_page()
            if inline:
                x = 110 - pdf.get_text_length("The value of", fontsize=10)
                page.insert_text((x, 103.88), "The value of", fontsize=10)
            for y in bars:
                page.draw_line((112, y), (140, y), width=0.4)
            for y, mark in [(98.4, "a"), (110, denominator)]:
                w = pdf.get_text_length(mark, fontname="symb", fontsize=8)
                page.insert_text((126 - w / 2, y), mark, fontname="symb", fontsize=8)
            for i in range(3):
                page.insert_text((48, 155 + 15 * i), "Other source text in this document.", fontsize=10)
            data = doc.tobytes()
        pg = extract(data, profile="reading", trace=True).pages[0]
        with pdf.open(stream=data, filetype="pdf") as doc:
            groups = []
            assert reading.paragraphs(doc[0], set(), groups) == pg.text
            assert pg.raw_text == doc[0].get_text()
        return pg, groups

    pg, groups = rendered([100])
    expr = r"\frac{a}{" + denominator + "}"
    expected = ("The value of " if inline else "") + expr
    assert pg.text.splitlines()[0] == expected
    (line,) = groups[0]
    assert line.equation == (not inline)
    assert line.expressions == ((expr,) if inline else ())
    sources = [
        trace["original"][slice(*span["source"])]
        for trace in (block["trace"] for block in pg.blocks)
        for span in trace["spans"]
        if span["output"] == [0, len(expected)]
    ]
    assert Counter(sources) == Counter((["The value of"] if inline else []) + ["a", denominator])
    for y in (111.5, 112, 112.5, 113):
        for bars in ([100, y], [y, 100]):
            assert rendered(bars) == (pg, groups)


def test_missing_denominator_cannot_take_a_letter_from_an_unrelated_next_row():
    host, top, _ = _lines()
    top = replace(top, x=121, right=123.5)
    merged = reading.Line(113, 93, 210, 108, "12345678 remains", 10, 0, 2)
    below = reading.Line(120, 104.25, 126, 117, "x", 10, 0, 3, math=True)
    with pdf.open() as doc:
        page = doc.new_page()
        page.draw_line((112, 100), (132.5, 100))
        result = reading.restore_formulas(page, [host, top, merged, below], 10)
    assert result[-1] is below
    assert all(r"\frac" not in row.text for row in result)


@pytest.mark.parametrize(
    "parts",
    [
        [(120, 98.4, "a", "symb", 5), (128, 98.4, "+", "symb", 5), (136, 98.4, "b", "symb", 5)],
        [(130.75, 95.6, "2", "symb", 3.5), (128, 98.4, "3", "symb", 5)],
        [(130.75, 92.0, "2", "symb", 3.5), (128, 98.4, "3", "symb", 5)],
        [(134, 98.4, "3", "symb", 5), (128, 98.4, "2", "symb", 5), (122, 98.4, "1", "symb", 5)],
        [(120, 98.4, "a", "helv", 5), (128, 98.4, "+", "symb", 5), (136, 98.4, "b", "helv", 5)],
    ],
)
def test_one_piece_of_a_split_numerator_must_not_become_the_whole_fraction(parts):
    digits = "123456789012"
    with pdf.open() as doc:
        page = doc.new_page()
        host = "The value of"
        page.insert_text((108 - pdf.get_text_length(host, fontsize=10), 103.88), host, fontsize=10)
        page.draw_line((112, 100), (144, 100), width=0.4)
        for x, y, char, font, size in parts:
            width = pdf.get_text_length(char, fontname=font, fontsize=size)
            page.insert_text((x - width / 2, y), char, fontname=font, fontsize=size)
        page.insert_text((113, 105.4), digits, fontname="symb", fontsize=5)
        for i in range(3):
            page.insert_text((48, 135 + 15 * i), "Other source text in this document.", fontsize=10)
        pg = extract(doc.tobytes(), profile="reading", trace=True).pages[0]
    assert r"\frac" not in pg.text and "/" not in pg.text
    assert Counter("".join(pg.raw_text.split())) == Counter("".join(pg.text.split()))


@pytest.mark.parametrize("mixed", [{0}, {0, 1, 2}])
@pytest.mark.parametrize("order", [(0, 1, 2), (2, 1, 0)])
def test_denominator_fused_to_following_text_does_not_borrow_the_next_numerator(mixed, order):
    digits = ["12345678", "123456789", "12345678912345"]
    with pdf.open() as doc:
        page = doc.new_page()
        for i in order:
            y = 100 + 10.5 * i
            label = ("First value", "Next value", "Last value")[i]
            page.insert_text((108 - pdf.get_text_length(label, fontsize=10), y + 3.88), label, fontsize=10)
            width = 2.5 * len(digits[i])
            page.draw_line((112, y), (114 + width, y), width=0.4)
            page.insert_text((113 + (width - 2.5) / 2, y - 1.6), "1", fontname="symb", fontsize=5)
            page.insert_text((113, y + 5.4), digits[i], fontname="symb", fontsize=5)
            if i in mixed:
                page.insert_text((120 + width, y + 3.88), digits[i] + " remains", fontsize=10)
        for i in range(4):
            page.insert_text((48, 155 + 15 * i), "Other source text in this document.", fontsize=10)
        data = doc.tobytes()
    pg = extract(data, profile="reading", trace=True).pages[0]
    with pdf.open(stream=data, filetype="pdf") as doc:
        groups = []
        assert reading.paragraphs(doc[0], set(), groups) == pg.text
        assert pg.raw_text == doc[0].get_text()
    ratios = [t for group in groups for row in group for t in row.expressions if "/" in t]
    assert ratios == ["1/" + value for i, value in enumerate(digits) if i not in mixed]
    assert Counter("".join(pg.raw_text.split())) == Counter("".join(pg.text.split()).replace("/", ""))
    assert all(not block["trace"].get("unmapped") for block in pg.blocks)


def _offset_rows(rows, bottom_up=True, reverse_marks=True):
    with pdf.open() as doc:
        page = doc.new_page()
        for y, host, top, lower, size, gap, rise, drop in rows[::-1] if bottom_up else rows:
            a, b = (pdf.get_text_length(s, fontname="symb", fontsize=size) for s in (top, lower))
            width = max(a, b) + 2
            page.insert_text((112 + width + gap, y + 3.88), "remains here", fontsize=10)
            page.insert_text((109 - pdf.get_text_length(host, fontsize=10), y + 3.88), host, fontsize=10)
            page.draw_line((112, y), (112 + width, y), width=0.4)
            marks = [(lower, y + drop, b), (top, y - rise, a)]
            for mark, baseline, w in marks if reverse_marks else marks[::-1]:
                page.insert_text((112 + (width - w) / 2, baseline), mark, fontname="symb", fontsize=size)
        for i in range(4):
            page.insert_text((48, 220 + 15 * i), "Other source text in this document.", fontsize=10)
        return doc.tobytes()


@pytest.mark.parametrize("spacing", [10, 10.5, 11, 12, 14])
@pytest.mark.parametrize("bottom_up", [False, True])
@pytest.mark.parametrize("reverse_marks", [False, True])
def test_merged_neighbor_does_not_displace_an_independent_denominator(spacing, bottom_up, reverse_marks):
    # Depending on grouping, c+d and the preceding "remains here" may
    # share a line whose whole bounding box covers the independent b.
    raw = _offset_rows(
        [
            (100, "The value of", "a+b", "b", 6, 0, 1.6, 6.9),
            (100 + spacing, "Next value of", "c+d", "x+y+z", 5, 5, 2.5, 4.75),
        ],
        bottom_up,
        reverse_marks,
    )
    pg = extract(raw, profile="reading", trace=True).pages[0]
    expr = r"\frac{a+b}{b}"
    assert pg.text.startswith("The value of " + expr)
    assert r"\frac{b}" not in pg.text
    with pdf.open(stream=raw, filetype="pdf") as doc:
        groups = []
        assert reading.paragraphs(doc[0], set(), groups) == pg.text
        assert pg.raw_text == doc[0].get_text()
        first = groups[0][0]
        assert first.expressions == (expr,)
    owners = [
        (trace["original"][slice(*span["source"])], pg.text[slice(*span["output"])])
        for trace in (block["trace"] for block in pg.blocks)
        for span in trace["spans"]
        if trace["original"][slice(*span["source"])] in ("a+b", "b")
    ]
    assert sorted(owners) == [("a+b", first.text), ("b", first.text)]


@pytest.mark.parametrize("gap", [6.9, 7.0, 7.15, 7.5, 8.0])
@pytest.mark.parametrize("overlay", [False, True])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("spacing, rise", [(18, 1.6), (15, 2.5), (14, 3.1), (11.5, 1.6)])
def test_extra_rule_cannot_own_the_next_wide_numerator(gap, overlay, reverse, spacing, rise):
    expected = []
    with pdf.open() as doc:
        page = doc.new_page()
        for i, n in enumerate((8, 9, 14)):
            y = 100 + spacing * i
            label = ("First value", "Next value", "Last value")[i]
            page.insert_text((108 - pdf.get_text_length(label, fontsize=10), y + 3.88), label, fontsize=10)
            digits = "12345678912345"[:n]
            width = 2.5 * n
            page.draw_line((112, y), (114 + width, y), width=0.4)
            page.draw_line((112, y + gap), (114 + width, y + gap), width=0.4, overlay=overlay)
            marks = [(113 + (width - 2.5) / 2, y - rise, "1"), (113, y + 5.4, digits)]
            for x, baseline, mark in marks[::-1] if reverse else marks:
                page.insert_text((x, baseline), mark, fontname="symb", fontsize=5)
            expected.append((label + " 1/" + digits, ("1/" + digits,)))
        for i in range(4):
            page.insert_text((48, 155 + 15 * i), "Third paragraph with supporting text.", fontsize=10)
        data = doc.tobytes()
    pg = extract(data, profile="reading", trace=True).pages[0]
    with pdf.open(stream=data, filetype="pdf") as doc:
        groups = []
        assert reading.paragraphs(doc[0], set(), groups) == pg.text
        assert [
            (line.text, line.expressions) for group in groups for line in group if line.expressions
        ] == expected
    owners = Counter(
        pg.text[slice(*span["output"])]
        for block in pg.blocks
        for span in block["trace"]["spans"]
        if span["rule"] == "inline-formula"
    )
    assert owners == Counter({text: 3 for text, _ in expected})


@pytest.mark.parametrize("spacing", [11, 12])
@pytest.mark.parametrize("reverse", [False, True])
def test_fractional_horizontal_offset_does_not_override_closer_vertical_edges(spacing, reverse):
    with pdf.open() as doc:
        page = doc.new_page()
        rows = [
            (100, "The value of", "a+b+c", "x", 1.6, 1.2),
            (100 + spacing, "Next value of", "2", "67", 2.5, 0),
        ]
        for y, label, top, lower, rise, offset in rows[::-1] if reverse else rows:
            page.insert_text((108 - pdf.get_text_length(label, fontsize=10), y + 3.88), label, fontsize=10)
            page.draw_line((112, y), (140, y), width=0.4)
            for mark, baseline, center in [(top, y - rise, 126), (lower, y + 6, 126 - offset)]:
                x = center - pdf.get_text_length(mark, fontname="symb", fontsize=7) / 2
                page.insert_text((x, baseline), mark, fontname="symb", fontsize=7)
        for i in range(4):
            page.insert_text((48, 180 + 15 * i), "Other words found in this document.", fontsize=10)
        pg = extract(doc.tobytes(), profile="reading", trace=True).pages[0]
    assert r"The value of \frac{a+b+c}{x}" in pg.text
    assert "Next value of 2/67" in pg.text


@pytest.mark.parametrize("spacing", [10, 10.5, 11, 12, 14])
@pytest.mark.parametrize("bottom_up", [False, True])
def test_lower_numerator_is_not_an_operand_when_a_closer_denominator_exists(spacing, bottom_up):
    with pdf.open() as doc:
        page = doc.new_page()
        rows = [(100, "The value of", "a+b", "45", 5.4), (100 + spacing, "Next value of", "2", "67", 6.2)]
        for y, label, top, bottom, drop in rows[::-1] if bottom_up else rows:
            a, b = (pdf.get_text_length(s, fontname="symb", fontsize=7) for s in (top, bottom))
            width = max(a, b) + 2
            page.insert_text((109 - pdf.get_text_length(label, fontsize=10), y + 3.88), label, fontsize=10)
            if y > 100:
                page.insert_text((113 + width, y + 3.88), "remains here", fontsize=10)
            page.draw_line((112, y), (112 + width, y), width=0.4)
            page.insert_text((112 + (width - b) / 2, y + drop), bottom, fontname="symb", fontsize=7)
            page.insert_text((112 + (width - a) / 2, y - 2.5), top, fontname="symb", fontsize=7)
        for i in range(4):
            page.insert_text((48, 240 + 15 * i), "Other source text in this document.", fontsize=10)
        data = doc.tobytes()
    pg = extract(data, profile="reading", trace=True).pages[0]
    assert "2/67" in pg.text and r"\frac{a+b}{2}" not in pg.text


def test_preceding_fused_denominator_above_the_next_numerator_is_not_a_split_mark():
    with pdf.open() as doc:
        page = doc.new_page()
        for y, host, top, bottom, gap, rise, tail, reverse in [
            (111, "Next value of", "2", "67", 8, 2.5, "remains here", False),
            (100, "The value of", "a", "g", 0, 1.6, "12 remains", True),
        ]:
            a, b = (pdf.get_text_length(s, fontname="symb", fontsize=7) for s in (top, bottom))
            width = max(a, b) + 2
            labels = [
                (109 - pdf.get_text_length(host, fontsize=10), y + 3.88, host, "helv", 10),
                (112 + width + gap, y + 3.88, tail, "helv", 10),
                (112 + (width - b) / 2, y + 6.9, bottom, "symb", 7),
                (112 + (width - a) / 2, y - rise, top, "symb", 7),
            ]
            page.draw_line((112, y), (112 + width, y), width=0.4)
            for x, baseline, value, font, size in labels[::-1] if reverse else labels:
                page.insert_text((x, baseline), value, fontname=font, fontsize=size)
        for i in range(4):
            page.insert_text((48, 240 + 15 * i), "Other source text in this document.", fontsize=10)
        raw = doc.tobytes()
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert "Next value of 2/67" in pg.text
    assert r"\frac{a}{2}" not in pg.text


@pytest.mark.parametrize(
    "mark, points, baseline, digit_y",
    [
        ("a", 5, 109.4, 109.4),
        ("2", 3.5, 106.5, 109.4),
        ("a", 7, 109.4, 109.4),
        ("a", 6, 109.406, 109.404),
        ("a", 7, 109.35, 109.4),
        ("a", 7, 109.6, 109.4),
    ],
)
def test_fused_piece_of_a_split_numerator_cannot_be_discarded(mark, points, baseline, digit_y):
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((48, 103.88), "First value of something", fontsize=10)
        page.insert_text(
            (108 - pdf.get_text_length("Next value of", fontsize=10), 114.88), "Next value of", fontsize=10
        )
        page.draw_line((112, 111), (144, 111), width=0.4)
        shifted = baseline != digit_y and mark == "a"
        x = 134 if shifted else 131 if points == 7 else 140
        page.insert_text((x, baseline), mark, fontname="symb", fontsize=points)
        start = 135.42 if x == 131 else 143
        page.insert_text((start, 103.88), "remains here", fontsize=10)
        page.insert_text((127, digit_y), "1", fontname="symb", fontsize=5)
        page.insert_text((113, 116.4), "123456789012", fontname="symb", fontsize=5)
        for i in range(4):
            page.insert_text((48, 250 + 15 * i), "Other source text in this document.", fontsize=10)
        data = doc.tobytes()
    pg = extract(data, profile="reading", trace=True).pages[0]
    assert "1/123456789012" not in pg.text
    assert "123456789012" in pg.text
    assert pg.text == extract(data, profile="reading").pages[0].text


@pytest.mark.parametrize("spacing", [10, 10.5, 11, 12, 14])
@pytest.mark.parametrize("bottom_up", [False, True])
@pytest.mark.parametrize("size", [4, 4.5, 5, 5.5, 6])
def test_a_nearer_denominator_wins_over_a_matching_font_in_the_next_row(spacing, bottom_up, size):
    with pdf.open() as doc:
        page = doc.new_page()
        rows = [(100, "First value", "1", "2345", size), (100 + spacing, "Next value", "6", "7890", 5)]
        for y, label, top, bottom, points in rows[::-1] if bottom_up else rows:
            page.insert_text((108 - pdf.get_text_length(label, fontsize=10), y + 3.88), label, fontsize=10)
            page.draw_line((112, y), (126, y), width=0.4)
            page.insert_text((117.75, y - 1.6), top, fontname="symb", fontsize=5)
            page.insert_text((119 - points, y + points + 0.4), bottom, fontname="symb", fontsize=points)
        for i in range(4):
            page.insert_text((48, 155 + 15 * i), "Other words found in this document.", fontsize=10)
        data = doc.tobytes()
    expected = [("First value 1/2345", ("1/2345",)), ("Next value 6/7890", ("6/7890",))]
    pg = extract(data, profile="reading", trace=True).pages[0]
    with pdf.open(stream=data, filetype="pdf") as doc:
        groups = []
        assert reading.paragraphs(doc[0], set(), groups) == pg.text
        assert [(l.text, l.expressions) for g in groups for l in g if l.expressions] == expected
    owners = {
        trace["original"][slice(*s["source"])]: pg.text[slice(*s["output"])]
        for trace in (b["trace"] for b in pg.blocks)
        for s in trace["spans"]
        if s["rule"] == "inline-formula"
    }
    assert owners["1"] == owners["2345"] == expected[0][0]
    assert owners["6"] == owners["7890"] == expected[1][0]


def test_several_more_distant_prior_claims_do_not_override_the_real_bar():
    host, top, bottom = _lines()
    prior = [
        replace(top, text="u", block=3, y=82, bottom=88.9),
        replace(top, text="v", block=4, y=83, bottom=90.1),
    ]
    for bars in [(89.2, 90.2, 100), (100, 90.2, 89.2)]:
        with pdf.open() as doc:
            page = doc.new_page()
            for y in bars:
                page.draw_line((112, y), (140.5, y), width=0.4)
            events = []
            result = reading.restore_formulas(
                page, [host, bottom, *prior, top], 10, on_merge=lambda *args, sink=events: sink.append(args)
            )
        assert [r.text for r in result] == [r"The value of \frac{1}{x+y+z}", "u", "v"]
        assert [[l.block for l in inputs] for _, inputs, _ in events] == [[0, 1, 2]]


@pytest.mark.parametrize("spacing, gap", [(10, 0), (11, 5)])
def test_a_tall_glyph_in_neighboring_prose_is_not_a_closer_denominator(spacing, gap):
    raw = _offset_rows(
        [
            (100, "The value of", "a+b", "b", 6, gap, 2.5, 6.9),
            (100 + spacing, "Next value of", "12", "123", 8, 3, 2.5, 9.2),
        ]
    )
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert pg.text.count(r"\frac{a+b}{b}") == 1
    assert r"\frac{b}" not in pg.text


def test_a_hidden_part_of_the_next_numerator_blocks_a_spurious_pair():
    raw = _offset_rows(
        [
            (100, "The value of", "12", "b", 7, 0, 1.6, 8.05),
            (111, "Next value of", "a+b", "b", 6, 0, 1.2, 6.9),
            (122, "Last value of", "a+b", "123", 5, 0, 2.5, 5.75),
        ]
    )
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert r"\frac{b}{123}" not in pg.text
    assert pg.text == extract(raw, profile="reading").pages[0].text
