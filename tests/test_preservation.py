"""Regression checks for source data that can resemble navigation metadata."""

import hashlib

import pymupdf as pdf
import pytest

from paperextract import extract
from paperextract.cache import Cache
from paperextract.engine import engine_id
from paperextract.formulas import formula_regions


@pytest.mark.parametrize("japanese", [False, True])
def test_measurements_at_page_edges_are_not_folios(japanese):
    with pdf.open() as d:
        for n in (120, 130, 140):
            p = d.new_page()
            p.insert_text((415, 42), f"N = {n}")
            p.insert_text((50, 61), f"Table {n - 119}. Outcome")
            if japanese:
                p.insert_text((50, 180), "日本語で書かれた論文の本文を読む。", fontname="japan")
            else:
                p.insert_text((50, 180), "Ordinary body text.")
            p.insert_text((50, 816), f"Study | Page {n // 10 - 11} of 3")
        original = d.tobytes()
    result = extract(original)
    for page, n in zip(result.pages, (120, 130, 140), strict=True):
        assert page.method == ("reading" if japanese else "native")
        assert f"N = {n}" in page.text
        assert f"Table {n - 119}." in page.text
        assert "Study | Page" not in page.text


def test_input_cannot_be_replaced_by_cache(tmp_path):
    with pdf.open() as d:
        d.new_page().insert_text((40, 65), "Even when the input has a JSON suffix")
        raw = d.tobytes()
    src = Cache(tmp_path, hashlib.sha256(raw).hexdigest(), engine_id(), extract(raw).options).path
    src.write_bytes(raw)
    assert "JSON suffix" in extract(src, cache_dir=tmp_path).text
    assert src.read_bytes() == raw


def test_rotation_keeps_pdf_coordinates_for_formulas():
    with pdf.open() as d:
        page = d.new_page(width=595, height=842)
        page.insert_text((50, 706), "x + y = 5")
        chunk = {"page_boxes": [{"class": "formula", "bbox": [45, 684, 112, 716]}]}
        for angle in (0, 90, 180, 270):
            page.set_rotation(angle)
            captured = []

            def read(png, captured=captured):
                pix = pdf.Pixmap(png)
                captured.append(min(pix.samples))
                return "x+y=5"

            warnings = []
            result = formula_regions(page, chunk, read, warnings)
            assert not warnings and len(result) == 1
            assert result[0]["bbox"] == [45, 684, 112, 716]
            assert len(captured) == 1 and captured[0] < 128
            assert page.rotation == angle


@pytest.mark.parametrize("angle", [90, 270])
def test_rotated_grid_keeps_original_cell_boxes(angle):
    pytest.importorskip("pymupdf4llm")
    with pdf.open() as doc:
        raw_page = doc.new_page(width=612, height=792)
        raw_page.set_rotation(angle)
        inverse = raw_page.derotation_matrix
        raw_page.insert_text(pdf.Point(125, 80) * inverse, "Table 1. Conditions", rotate=angle)
        for i in range(4):
            raw_page.draw_line(pdf.Point(125, 100 + 24 * i) * inverse, pdf.Point(425, 100 + 24 * i) * inverse)
            raw_page.draw_line(
                pdf.Point(125 + 100 * i, 100) * inverse, pdf.Point(125 + 100 * i, 172) * inverse
            )
        for i, row in enumerate(
            [["Group", "Mean", "SD"], ["Active", "12.4", "3.2"], ["Control", "9.1", "2.4"]]
        ):
            for j, value in enumerate(row):
                point = pdf.Point(130 + 100 * j, 116 + 24 * i) * inverse
                raw_page.insert_text(point, value, rotate=angle)
        data = doc.tobytes()
        result = extract(data, tables="auto").pages[0]
        assert result.rotation == angle
        target = ["Active", "12.4", "3.2"]
        table = next(t for t in result.tables if target in t["rows"])
        row = table["rows"].index(target)
        source = pdf.Rect(table["cell_boxes"][row][0]) + (-1, -1, 1, 1)
        assert raw_page.get_text("text", clip=source).strip() == "Active"
        assert raw_page.rotation == angle
