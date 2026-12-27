"""Exercise the PDF adapter with synthetic pages and independently specified evidence."""

import json
from copy import deepcopy

import pymupdf as pdf
import pytest

from paperextract import Document, Page, extract, iter_blocks
from paperextract.cli import main
from paperextract.document_blocks import Block, Source, markdown
from paperextract.tables import _coordinate_table


def _pages():
    with pdf.open() as doc:
        first = doc.new_page()
        first.insert_text((40, 90), "10")
        first.insert_text((40 + pdf.get_text_length("10"), 86), "-4", fontsize=7)
        doc.new_page()
        last = doc.new_page(width=440, height=600)
        pix = pdf.Pixmap(pdf.csRGB, pdf.IRect(0, 0, 100, 50), 0)
        pix.clear_with(128)
        last.insert_image((60, 100, 260, 200), pixmap=pix)
        last.set_rotation(90)
        doc.set_page_labels([{"startpage": 0, "style": "D", "firstpagenum": 22}])
        return doc.tobytes()


def test_page_body_keeps_raw_evidence_blank_pages_and_unrotated_image_coordinates(tmp_path):
    raw = _pages()
    ordinary = extract(raw, cache_dir=tmp_path)
    assert "figures" not in ordinary.options
    assert all("figures" not in page for page in ordinary.as_dict()["pages"])
    assert [b.kind for b in iter_blocks(ordinary)] == ["paragraph"] * 3

    doc = extract(raw, figures=True, cache_dir=tmp_path)
    saved = doc.as_dict()
    assert Document.from_dict(json.loads(json.dumps(saved))) == doc
    assert extract(raw, figures=True, cache_dir=tmp_path) == doc
    assert len(list(tmp_path.glob("*.json"))) == 2
    assert (doc.text, doc.markdown) == (ordinary.text, ordinary.markdown)
    assert doc.pages[-1].label == "24" and doc.pages[-1].rotation == 90
    assert doc.pages[-1].figures == [{"source": "pdf-image", "bbox": [60, 100, 260, 200], "verified": False}]
    blocks = list(iter_blocks(doc))
    assert blocks == [
        Block("paragraph", "10⁻⁴", raw_text="10-4\n", source=Source(page=1)),
        Block("paragraph", "", raw_text="", source=Source(page=2)),
        Block("paragraph", "", raw_text="", source=Source(page=3)),
        Block("figure", "", source=Source(page=3, bbox=(60, 100, 260, 200))),
    ]
    assert blocks == [b for page in doc.pages for b in iter_blocks(page)]
    assert doc.as_dict() == saved


def test_scan_and_recognized_equation_are_never_presented_as_original_pdf_text():
    page = Page(3, "B", 400, 500, 0, "scan-ocr", "", "〔OCR・原本未照合〕\nEstimated.", [])
    page.formulas = [
        {"bbox": [10, 30, 130, 65], "tex": "x^{2}", "ocr_original": "$x^{2}$", "verified": False},
        {"bbox": [15, 75, 90, 120], "label": "7", "verified": False},
    ]
    page.review_text = "Alternative reading."
    page.supplements = [{"kind": "formula", "tex": "from XML", "label": "8"}]
    body, first, second = iter_blocks(page)
    assert body.raw_text == "" and body.text == page.text
    assert first == Block("formula", "x^{2}", source=Source(page=3, bbox=(10, 30, 130, 65)))
    assert second == Block("formula", "", source=Source(page=3, bbox=(15, 75, 90, 120)))


@pytest.mark.parametrize("rotate", [False, True])
def test_blank_cells_and_spanning_headings_retain_columns_and_each_source_box(rotate):
    def box(x, y, w=30):
        return [y, x, y + 20, x + w] if rotate else [x, y, x + w, y + 20]

    page = Page(2, "iv", 400, 500, 0, "reading", "Raw\n", "Body", [])
    page.tables = [
        {
            "method": "rules",
            "bbox": [0, 0, 120, 120],
            "rows": [["A|B", None, "", "C"], ["01", "", "3\n<4", "5"]],
            "cell_boxes": [
                [box(0, 0, 60), None, box(60, 0), box(90, 0)],
                [box(0, 20), box(30, 20), box(60, 20), box(90, 20)],
            ],
        },
        {"method": "coordinates", "rows": [["Z", "", "09"]], "cell_boxes": [[box(0, 60), None, box(60, 60)]]},
    ]
    before = deepcopy(page)
    body, title, data, other = iter_blocks(page)
    assert body.raw_text == "Raw\n" and body.text == "Body"
    assert title.source == Source(page=2, table=1, row=1, bbox=(0, 0, 120, 120))
    assert [(c.text, c.column, c.span) for c in title.cells] == [("A|B", 1, 2), ("", 3, 1), ("C", 4, 1)]
    assert [c.column for c in data.cells] == [1, 2, 3, 4]
    assert data.cells[1].source == Source(page=2, table=1, row=2, bbox=tuple(box(30, 20)))
    assert other.source == Source(page=2, table=2, row=1)
    assert other.cells[1].source.bbox is None
    assert [c.text for c in other.cells] == ["Z", "", "09"]
    assert all(b.raw_text is None and b.text == "" for b in (title, data, other))
    assert r"| A\|B |  |  | C |" in markdown(iter_blocks(page))
    assert "| 01 |  | 3<br>&lt;4 | 5 |" in page.markdown()
    assert page == before
    page.tables[0]["cell_boxes"][1][1][0] += 50
    assert data.cells[1].source.bbox == tuple(box(30, 20))


def test_existing_markdown_and_cli_bundle_are_unchanged(tmp_path):
    page = Page(1, "", 400, 500, 0, "native", "a\n", "a", [])
    page.tables = [
        {
            "rows": [["A", "B"], [r"a\b|c", "<d>&\r\ne"]],
            "header_rows": [0],
            "column_headers": [["A"], ["B"]],
        }
    ]
    page.formulas = [{"bbox": [1, 2, 3, 4], "tex": "y=2"}]
    assert page.markdown() == (
        "## PDF 1\n\na\n\n### Table candidate 1.1\n\n| A | B |\n|---|---|\n"
        r"| a\\b\|c | &lt;d&gt;&amp;<br>e |"
        "\n\n### Formula candidate 1.1\n\n\\[\ny=2\n\\]"
    )
    path, out = tmp_path / "synthetic.pdf", tmp_path / "bundle"
    path.write_bytes(_pages())
    assert main([str(path), "--format", "bundle", "-o", str(out)]) == 0
    data = json.loads((out / "document.json").read_bytes())
    assert all("figures" not in p for p in data["pages"])
    assert (out / "body.txt").read_bytes() == "10⁻⁴\n\f\n\f\n\f".encode()
    assert (out / "body.md").read_bytes() == "## PDF 1\n\n10⁻⁴\n\n## PDF 2\n\n\n\n## PDF 3\n\n\n".encode()


@pytest.mark.parametrize("angle", [0, 90, 180, 270])
def test_single_value_on_a_short_pdf_row_stays_in_column_five(angle):
    # Use actual PDF coordinates: at 180 degrees column five is physically on
    # the left, while at 90 and 270 its position follows the vertical axis.
    with pdf.open() as doc:
        page = doc.new_page(width=600, height=750)
        page.set_rotation(angle)
        rows = [
            ["Label", "Mean", "SE", "Time", "Score"],
            ["Green", "17.5", "1.1", "8.2", "81.4"],
            ["Yellow", "23.2", "4.6", "3.4", "91.5"],
            ["", "", "", "", "3.3"],
            ["Blue", "13.8", "2.2", "9.3", "71.3"],
        ]
        for i, row in enumerate(rows):
            for x, value in zip([50, 150, 260, 360, 470], row, strict=True):
                if value:
                    origin = pdf.Point(x, 90 + i * 21) * page.derotation_matrix
                    page.insert_text(origin, value, fontsize=10, rotate=angle)
        lines = [line for b in page.get_text("dict", flags=0)["blocks"] for line in b.get("lines", ())]
        table = _coordinate_table(lines, page.cropbox)
        pg = extract(doc.tobytes()).pages[0]
    pg.tables = [table]
    assert table["column_count"] == 5 and table["rows"][3] == ["3.3"]
    (block,) = [b for b in iter_blocks(pg) if b.source.row == 4]
    (cell,) = block.cells
    assert (cell.text, cell.column) == ("3.3", 5)
    assert cell.source.bbox == tuple(table["cell_boxes"][3][0])
    assert table["rows"][3] == ["3.3"]


def test_short_heading_uses_the_aligned_column_and_warns_when_ambiguous():
    page = Page(1, "", 600, 800, 0, "native", "", "", [])
    page.tables = [
        {
            "method": "coordinates",
            "column_count": 3,
            "rows": [["群", "平均"], ["青", "10.4", "32.8"], ["赤", "12.4", "35.2"]],
            "cell_boxes": [
                [[60, 10, 80, 20], [288, 10, 310, 20]],
                [[60, 30, 80, 40], [178, 30, 198, 40], [288, 30, 308, 40]],
                [[60, 50, 80, 60], [178, 50, 198, 60], [288, 50, 308, 60]],
            ],
        }
    ]
    title = list(iter_blocks(page))[1]
    assert [(c.text, c.column) for c in title.cells] == [("群", 1), ("平均", 3)]
    page.tables[0]["cell_boxes"][0][1] = [233, 10, 253, 20]
    with pytest.warns(UserWarning, match="uncertain columns"):
        title = list(iter_blocks(page))[1]
    assert [c.text for c in title.cells] == ["群", "平均"]


def test_merged_cells_need_no_complete_reference_row_and_do_not_invent_blanks():
    page = Page(1, "", 600, 800, 0, "native", "", "", [])
    page.tables = [
        {
            "method": "rules",
            "rows": [["前半の結果", None, "平均", "偏差"], ["区分", "後半の結果", None, ""]],
            "cell_boxes": [
                [[60, 10, 280, 30], None, [280, 10, 390, 30], [390, 10, 500, 30]],
                [[60, 30, 170, 50], [170, 30, 390, 50], None, [390, 30, 500, 50]],
            ],
        },
        {
            "method": "rules",
            "rows": [["課題", "条件", None], [None, "A", "B"]],
            "cell_boxes": [
                [[10, 10, 30, 50], [30, 10, 70, 30], None],
                [None, [30, 30, 50, 50], [50, 30, 70, 50]],
            ],
        },
    ]
    _, first, second, top, bottom = iter_blocks(page)
    assert [(c.column, c.span) for c in first.cells] == [(1, 2), (3, 1), (4, 1)]
    assert [(c.column, c.span) for c in second.cells] == [(1, 1), (2, 2), (4, 1)]
    assert second.cells[2].text == "" and second.cells[2].source.bbox == (390, 30, 500, 50)
    assert [(c.column, c.span) for c in top.cells] == [(1, 1), (2, 2)]
    assert [(c.column, c.text) for c in bottom.cells] == [(2, "A"), (3, "B")]


def test_markdown_presentation_is_removed_only_from_markdown_candidates():
    page = Page(1, "", 600, 800, 0, "native", "", "", [])
    row = ["**Name**", "文字<br>追加", "&lt;.05", "a_b_c", "x * y", "2 < 4"]
    page.tables = [{"method": method, "rows": [row.copy()]} for method in ("markdown", "coordinates")]
    _, formatted, literal = iter_blocks(page)
    assert [c.text for c in formatted.cells] == ["Name", "文字\n追加", "<.05", "a_b_c", "x * y", "2 < 4"]
    assert [c.text for c in literal.cells] == row
    assert "文字<br>追加 | &lt;.05" in markdown([formatted])
    assert page.tables[0]["rows"] == [row]
