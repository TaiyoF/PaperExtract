"""Check printed contents lists with wrapped titles, surrounding text, columns and look-alikes."""

import pymupdf as pdf
import pytest

from paperextract import reading


def read(rows, **font):
    """Print (y, (x, text), ...) rows on one page and return its paragraphs, line groups and entries."""
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=800)
        for y, *cells in rows:
            for x, text in cells:
                page.insert_text((x, y), text, fontsize=10, **font)
        groups, toc = [], {}
        return reading.paragraphs(page, set(), groups, toc).split("\n\n"), groups, toc


def test_wrapped_titles_levels_and_surrounding_text():
    parts, groups, toc = read(
        [
            (90, (60, "This report describes a synthetic study.")),
            (130, (60, "Contents")),
            (160, (60, "1 Introduction"), (530, "1")),
            (190, (74, "Shared expectations and")),
            (203, (74, "personal beliefs . . . . . . ."), (530, "12")),
            (233, (60, "1.2"), (100, "Design"), (530, "15")),
            (263, (110, "Materials"), (530, "18")),
            (320, (60, "The list ends before this sentence.")),
        ]
    )
    assert parts == [
        "This report describes a synthetic study.",
        "Contents",
        "1 Introduction 1",
        "Shared expectations and personal beliefs 12",
        "1.2 Design 15",
        "Materials 18",
        "The list ends before this sentence.",
    ]
    assert toc == {
        2: {"folio": "1", "level": 0, "dotted": False},
        3: {"folio": "12", "level": 1, "dotted": True},
        4: {"folio": "15", "level": 1, "dotted": False},
        5: {"folio": "18", "level": 2, "dotted": False},
    }
    assert [[round(line.x) for line in group] for group in groups] == [
        [60], [60], [60, 530], [74, 74, 530], [60, 100, 530], [110, 530], [60],
    ]  # fmt: skip


def test_japanese_list_stays_in_order_across_columns():
    left = [("はじめに", "ⅰ"), ("第1章 社会規範の測定方法", "1"), ("実験の手続きと参加者の構成", "8")]
    right = [("第2章 結果と考察のまとめ", "21"), ("推定値の比較と感度分析", "30"), ("参考文献", "44")]
    rows = [(100, (45, "目次"))]
    for x, edge, entries in ((45, 270, left), (330, 555, right)):
        rows += [
            (130 + 24 * i, (x, title + "………………………"), (edge - 12, folio))
            for i, (title, folio) in enumerate(entries)
        ]
    parts, groups, toc = read(rows, fontname="japan")
    assert parts == ["目次", *(f"{title} {folio}" for title, folio in left + right)]
    assert [entry["folio"] for entry in toc.values()] == [folio for _, folio in left + right]
    assert [group[0].x for group in groups] == [45] * 4 + [330] * 3


@pytest.mark.parametrize(("before", "title"), [("Part I Theory", "Design"), ("Overview text", "1 Design")])
def test_parts_and_numbered_sections_do_not_merge_into_wrapped_entries(before, title):
    parts, _, toc = read(
        [
            (80, (60, "Contents")),
            (110, (60, "Introduction"), (530, "1")),
            (150, (60, before)),
            (164, (60, title + " . . . . . . ."), (530, "5")),
            (200, (60, "References"), (530, "15")),
        ]
    )
    assert parts[2:4] == [before, title + " 5"]
    assert list(toc) == [1, 3, 4]


def test_unknown_gap_above_a_wrapped_title_does_not_shift_the_entry_indices():
    printed = [
        (80, 90, "Contents"),
        (110, float("nan"), "Introduction ...... 1"),
        (150, 160, "A wrapped"),
        (164, 174, "title ...... 5"),
        (190, 200, "References ...... 10"),
    ]
    order = [
        (0, reading.Line(60, y, 540, bottom, text, 10, 0, i)) for i, (y, bottom, text) in enumerate(printed)
    ]
    with pdf.open() as doc:
        parts, groups, toc = reading.toc_paragraphs(doc.new_page(), order, 10, set())
    assert parts == ["Contents", "Introduction 1", "A wrapped title 5", "References 10"]
    assert [line.block for line in groups[2]] == [2, 3]
    assert list(toc) == [1, 2, 3]


def test_invalid_folio_edge_is_reported_even_on_a_short_list():
    texts = ["Contents", "First ...... 1", "No title here", "Notes"]
    order = [
        (0, reading.Line(60, y, float("nan") if i == 1 else 540, y + 10, value, 10, 0, i))
        for i, (y, value) in enumerate(zip(range(50, 170, 30), texts, strict=True))
    ]
    with pdf.open() as doc, pytest.raises(ValueError, match="NaN"):
        reading.toc_paragraphs(doc.new_page(), order, 10, set())


@pytest.mark.parametrize(
    "rows",
    [
        [(100 + 20 * i, (60, "Survey wave"), (530, str(1990 + i))) for i in range(6)],
        [(80, (60, "Table 2. Item counts"))]
        + [(100 + 20 * i, (60, f"Group {'ABCDEF'[i]}"), (530, str(3 + i))) for i in range(6)],
        [(100 + 20 * i, (60, "Mean score"), (300, "4.5"), (530, str(3 + i))) for i in range(6)],
    ],
    ids=["years", "labeled-table", "numeric-columns"],
)
def test_aligned_numbers_alone_do_not_make_a_contents_list(rows):
    assert read(rows)[2] == {}
