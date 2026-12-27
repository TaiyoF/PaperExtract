"""Check the page-level reading contract independently of document reflow."""

import pymupdf as pdf

from paperextract import reading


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
