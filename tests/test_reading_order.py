"""Check the page-level reading contract independently of document reflow."""

import pymupdf as pdf

from paperextract import reading, reading_order


def test_column_order_keeps_each_line_with_its_own_paragraph():
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        for x, side in [(320, "Right"), (42, "Left")]:
            for i in range(3):
                page.insert_text((x, 100 + 18 * i), f"{side} column {i}: an example of printed text.")
        groups = []
        body = reading.paragraphs(page, set(), groups)
        expected = [
            f"{side} column {i}: an example of printed text." for side in ("Left", "Right") for i in range(3)
        ]
        assert body.split("\n\n") == expected
        assert [[line.text for line in group] for group in groups] == [[part] for part in expected]
        assert [group[0].x for group in groups] == [42] * 3 + [320] * 3


def test_contents_use_paragraph_indices_while_preserving_printed_folios():
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.insert_text((60, 95), "Contents", fontsize=15)
        entries = [("Preface", "vii"), ("Chapter 1", "1"), ("Smith et al.", "12"), ("References", "40")]
        for i, (title, folio) in enumerate(entries):
            page.insert_text((60, 130 + i * 24), title + " . . . . . . . . . . . . .")
            page.insert_text((530, 130 + i * 24), folio)
        groups, toc = [], {}
        body = reading.paragraphs(page, set(), groups, toc)
        assert body.split("\n\n") == ["Contents", *(f"{name} {number}" for name, number in entries)]
        assert len(groups) == len(entries) + 1
        assert list(toc) == [1, 2, 3, 4]
        for index, (_, folio) in enumerate(entries, 1):
            assert toc[index]["dotted"]
            assert toc[index]["folio"] == groups[index][-1].text == folio
        assert reading.parse_toc_folio("p. vii") == ("r", 7)
        assert reading.parse_toc_folio("１２") == ("a", 12)


def test_margin_exclusion_and_raw_page_fallback_stay_distinct():
    with pdf.open() as doc:
        for i in range(3):
            doc.new_page().insert_text((42, 25), f"Example report {i + 1}")
        heads = reading.running_heads(doc)
        assert heads == {("top", "Example report")}
        page = doc[0]
        assert reading.paragraphs(page, heads) == "Example report 1"
        assert reading.paragraphs(page, heads, margin_blocks={0}) == ""
        assert reading.paragraphs_from_lines(page, [], margin_blocks=set()) == ""


def test_joins_preserve_compounds_and_only_drop_discretionary_hyphens():
    assert reading.join_lines("self-", "reported") == "self-reported"
    assert reading.join_lines("predic-", "tive") == "predictive"
    assert reading.join_lines("soft\u00ad", "hyphen") == "softhyphen"
    assert reading.join_lines("日本語", "の段落") == "日本語の段落"


def test_fraction_uses_the_rule_and_denominator_order_across_fonts():
    with pdf.open() as doc:
        page = doc.new_page(width=500, height=700)
        page.draw_line((150, 180), (200, 180))
        page.insert_text((170, 176), "2", fontname="symb", fontsize=12)
        page.insert_text((181, 192), "4", fontname="symb", fontsize=12)
        page.insert_text((152, 192), "3+", fontsize=12)
        groups = []
        assert reading.paragraphs(page, set(), groups) == r"\frac{2}{3+4}"
        [[formula]] = groups
        assert formula.standalone_fraction
        assert (formula.x, formula.right) == (150, 200)
        assert formula.joined_denominators == ((150, 200, 180, "3+4"),)


def test_sum_limits_share_the_expression_range_across_blocks():
    rows = [
        reading.Line(20, 40, 50, 50, "∑^{n}", 10, 0, 0, ranges=((0, 5),)),
        reading.Line(51, 40, 90, 52, "_{i} x", 10, 0, 1, ranges=((0, 4), (5, 6))),
    ]
    (line,) = reading.combine_limits(rows)
    assert line.text == "∑^{n}_{i} x"
    assert line.ranges == ((0, 9), (10, 11))
    assert (line.x, line.y, line.right, line.bottom) == (20, 40, 90, 52)


def test_margin_notes_follow_the_body_despite_overlapping_baselines():
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=740)
        for i in range(5):
            text = f"Main body line {i} extends across enough space to align the prose of this article."
            page.insert_text((42, 110 + 18 * i), text, fontsize=10)
        for i in range(3):
            page.insert_text((480, 110 + 15 * i), f"Note {i}", fontsize=8)
        rows = reading.article_order(page, list(reading.lines(page, set())))
        assert [col for col, _ in rows] == [0] * 5 + [3] * 3
        assert reading.paragraphs(page, set()).split("\n\n") == [line.text for _, line in rows]


def test_upside_down_ocr_box_uses_the_reversed_line_origin():
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        page.set_rotation(180)
        line = {"dir": (-1, 0), "spans": [{"text": "Reverse", "origin": (40, 30)}]}
        assert reading.upright(page, (10, 20, 40, 32), line) == (560, 760, 590, 772)


def test_margin_detection_keeps_folios_on_the_right_and_rejects_a_crossed_gutter():
    body = [reading.Line(160, y, 440, y + 10, "Text", 10, 0, i) for i, y in enumerate(range(100, 180, 20))]
    left = reading.Line(30, 120, 90, 130, "7", 8, 0, 4)
    right = reading.Line(480, 120, 530, 130, "8", 8, 0, 5)
    rows = body + [left, right]
    assert [line for col, line in reading.margin_column_order(rows, 600) if col == 3] == [left]
    # A table cell crosses the gutter on the left. The right side is still all folios.
    crossed = reading.Line(80, 116, 180, 126, "Cell", 10, 0, 6)
    assert reading.margin_column_order(rows + [crossed], 600) is None
    # A second note on the right means that side is not a column of bare page numbers.
    note = reading.Line(480, 140, 530, 150, "Note", 8, 0, 7)
    order = reading.margin_column_order(rows + [crossed, note], 600)
    assert [line for col, line in order if col == 3] == [right, note]


def test_reuse_column_order_only_until_the_text_or_geometry_changes(monkeypatch):
    classified = []
    original = reading_order.column_order

    def classify(rows, width):
        classified.append([line.text for line in rows])
        return original(rows, width)

    monkeypatch.setattr(reading_order, "column_order", classify)
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 100), "An ordinary paragraph.")
        assert reading.paragraphs(page, set()) == "An ordinary paragraph."
        assert classified == [["An ordinary paragraph."]]
        classified.clear()
        page = doc.new_page()
        page.draw_line((150, 180), (200, 180))
        page.insert_text((170, 176), "2", fontname="symb", fontsize=12)
        page.insert_text((171, 192), "3", fontname="symb", fontsize=12)
        body = reading.paragraphs(page, set())
        assert classified == [["2", "3"], [body]]
