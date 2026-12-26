"""Geometry checks against generated pages, independent of the publication corpus."""

import pymupdf as pdf
import pytest

from paperextract import extract
from paperextract.grid import unwrap_label
from paperextract.tables import _annotate, _coordinate_table, repeated_columns, select_tables


def lines(page):
    return [line for b in page.get_text("dict", flags=0)["blocks"] for line in b.get("lines", ())]


def region(page, bbox):
    return select_tables(
        page, {"text": "", "page_boxes": [dict(bbox=bbox, pos=(0, 0), **{"class": "table"})]}, []
    )


def place(page, x, y, row, step=90, rotate=0):
    for j, value in enumerate(row):
        if value:
            page.insert_text(
                (x + j * step, y) if not rotate else (x, y - j * step), value, fontsize=10, rotate=rotate
            )


ROWS = [
    ["Condition", "Mean", "SD", "n"],
    ["Treatment", "14.4", "1.2", "14"],
    ["Control", "12.1", "1.5", "23"],
    ["Other", "11.0", "1.2", "10"],
]


def test_side_by_side_with_two_captions_and_independent_columns():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((35, 74), "Table 5")
        page.insert_text((311, 66), "Table 6")
        for i, row in enumerate(ROWS):
            place(page, 35, 100 + i * 17, row, 65)
            place(page, 311, 100 + i * 17, [row[0], row[2], row[3]], 73)
        got = region(page, [34, 85, 540, 160])
    assert len(got) == 2
    assert got[0]["rows"] == ROWS
    assert got[1]["rows"] == [[row[0], row[2], row[3]] for row in ROWS]
    assert got[0]["bbox"][2] < got[1]["bbox"][0]


def test_identical_repeated_labels_are_not_independent_table_captions():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((35, 74), "Table 1")
        page.insert_text((245, 74), "Table 1")
        for i, row in enumerate(ROWS):
            place(page, 35, 100 + i * 18, row, 104)
        (table,) = region(page, [30, 86, 450, 166])
        assert table["rows"] == ROWS


def test_caption_inside_large_region_does_not_join_unrelated_measures():
    with pdf.open() as doc:
        page = doc.new_page()
        for y in [100, 213]:
            page.insert_text((42, y - 20), "Table 1" if y == 100 else "Table 2")
            for i, row in enumerate(ROWS):
                place(page, 42, y + i * 17, row)
        tables = region(page, [40, 87, 380, 280])
        assert [t["rows"] for t in tables] == [ROWS, ROWS]


def test_turned_table_keeps_original_pdf_cell_coordinates():
    with pdf.open() as doc:
        page = doc.new_page()
        for j, row in enumerate(ROWS):
            place(page, 72 + 22 * j, 600, row, rotate=90)
        table = _coordinate_table(lines(page), [50, 285, 153, 605])
        assert table["orientation"] == 90 and table["rows"] == ROWS
        for values, boxes in zip(table["rows"], table["cell_boxes"], strict=True):
            for value, box in zip(values, boxes, strict=True):
                assert page.get_textbox(pdf.Rect(box) + (-1, -1, 1, 1)).strip() == value


def test_sparse_values_keep_empty_cells_and_multiline_labels():
    with pdf.open() as doc:
        page = doc.new_page()
        for j, row in enumerate(ROWS):
            place(page, 50, 100 + 20 * j, row)
        place(page, 50, 180, ["Long label", "8.4", "", "19"])
        place(page, 50, 192, ["continued"])
        place(page, 50, 210, ["More", "9.3", "", "22"])
        table = _coordinate_table(lines(page), [40, 80, 390, 224])
        assert table["rows"][-1] == ["More", "9.3", "", "22"]
        assert table["cell_boxes"][-1][2] is None
        assert table["rows"][-2] == ["Long label\ncontinued", "8.4", "", "19"]
        assert table["cell_boxes"][-2][0][3] > 192
    assert unwrap_label("inter-\nvention") == "intervention"
    assert unwrap_label("1-\n2") == "1-\n2"


def test_parent_headings_preserve_groups():
    table = {
        "rows": [
            ["", "", "Treatment", "", "Control"],
            ["Outcome", "Mean", "SD", "Mean", "SD"],
            ["Time", "14.4", "1.2", "12.1", "1.5"],
        ]
    }
    _annotate(table)
    assert table["header_rows"] == [0, 1]
    assert table["column_headers"] == [
        ["Outcome"],
        ["Treatment", "Mean"],
        ["Treatment", "SD"],
        ["Control", "Mean"],
        ["Control", "SD"],
    ]


def test_auto_detects_unlabelled_continuation_but_not_normal_prose():
    pytest.importorskip("pymupdf4llm")
    with pdf.open() as doc:
        page = doc.new_page()
        for i in range(5):
            page.draw_line((40, 100 + 24 * i), (440, 100 + 24 * i))
            page.draw_line((40 + 100 * i, 100), (40 + 100 * i, 196))
        for i, row in enumerate(ROWS):
            place(page, 45, 116 + i * 24, row, 100)
        page = doc.new_page()
        for i in range(9):
            page.insert_text((40, 80 + i * 20), f"The observation {i} was significant at p < .05.")
        got = extract(doc.tobytes(), tables="auto")
    assert got.pages[0].tables[0]["rows"] == ROWS
    assert not repeated_columns(got.pages[1].blocks)
    assert not got.pages[1].tables and not got.pages[1].warnings


def test_native_power_is_distinguished_from_subtraction():
    with pdf.open() as doc:
        page = doc.new_page()
        base = "The test yielded p < 10"
        page.insert_text((45, 80), base, fontsize=11)
        page.insert_text((45 + pdf.get_text_length(base, fontsize=11), 76), "-4", fontsize=7)
        page.insert_text((45, 120), "The difference was 10-4.", fontsize=11)
        p = extract(doc.tobytes()).pages[0]
    assert "p < 10⁻⁴" in p.text and "10-4." in p.text
    assert "p < 10-4" in p.raw_text and "10⁻⁴" not in p.raw_text
