import json
import subprocess
import sys

import pymupdf as pdf
import pytest

from paperextract import extract
from paperextract.formulas import formula_regions, normalize_tex
from paperextract.glyphs import _correct
from paperextract.tables import _coordinate_table, _markdown_table, select_tables


def test_exact_code_and_context_only():
    verified = {(b"32", b"0032"): (b"2212", "checked")}
    cmap = b"<32> <0032>\n2 beginbfchar <32><0032> <32><0061> endbfchar"
    events = []
    assert _correct(cmap, {}, events) == cmap and events == []
    changed = _correct(cmap, verified, events)
    assert changed == b"<32> <0032>\n2 beginbfchar <32> <2212> <32><0061> endbfchar"
    assert events == [{"code": "32", "original": "2", "replacement": "−", "outline_sha256": "checked"}]


def test_preserve_table_values_and_boundaries():
    table = _markdown_table("| Item | M | SD |\n|---|---|---|\n| A\\|B | −2.15 | 0.02 |", [0, 0, 25, 10])
    assert table["rows"][1] == ["A|B", "−2.15", "0.02"]
    with pdf.open() as doc:
        p = doc.new_page()
        p.insert_text((30, 72), "Table 1")
        for y, cells in [
            (100, ("Group", "Mean", "SD")),
            (115, ("Treatment", "-2.15", "0.02")),
        ]:
            for x, val in zip((40, 240, 320), cells, strict=True):
                p.insert_text((x, y), val)
        box = [35, 82, 390, 123]
        lines = [line for b in p.get_text("dict", flags=0)["blocks"] for line in b.get("lines", ())]
        tab = _coordinate_table(lines, box)
        assert tab["rows"][1] == ["Treatment", "-2.15", "0.02"]
        assert tab["cell_boxes"][1][1][0] == 240
        chunk = {
            "text": "",
            "page_boxes": [{"class": "table", "bbox": box, "pos": [0, 0]}],
        }
        got = select_tables(p, chunk, [])
    assert got[0]["method"] == "coordinates"
    assert got[0]["supported_rows"] == [1]


def test_formula_syntax_and_ocr_are_separate_from_text():
    assert normalize_tex(r"$$x=2$$ $$+y \eqno(3)$$") == r"x=2 +y \tag{3}"
    assert normalize_tex(r"\[a=b\]") == "a=b"
    assert normalize_tex("x" * 4001) == ""
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 110), "x = 3")
        chunk = {"page_boxes": [{"class": "formula", "bbox": [45, 90, 90, 120]}]}
        captured = []

        def recognize(img):
            captured.append(img)
            return r"\[x=3 \eqno(2)\]"

        warnings = []
        (item,) = formula_regions(page, chunk, recognize, warnings)
        assert not warnings and captured[0].startswith(b"\x89PNG")
        assert item["tex"] == r"x=3 \tag{2}" and item["verified"] is False
        assert page.get_text().strip() == "x = 3"
        (item,) = formula_regions(page, chunk, lambda _: None, warnings)
        assert "tex" not in item and "formula-ocr-unavailable" in warnings


def test_actual_layout_stdout_is_valid_json(tmp_path):
    pytest.importorskip("pymupdf4llm")
    path = tmp_path / "table.pdf"
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 80), "Table 1. Scores")
        for i in range(4):
            page.draw_line((40, 100 + 24 * i), (340, 100 + 24 * i))
            page.draw_line((40 + 100 * i, 100), (40 + 100 * i, 172))
        for i, row in enumerate(
            [
                ["Group", "Mean", "SD"],
                ["Active", "12.4", "3.2"],
                ["Control", "9.1", "2.4"],
            ]
        ):
            for j, s in enumerate(row):
                page.insert_text((45 + 100 * j, 116 + 24 * i), s)
        doc.save(path)
    run = subprocess.run(
        [
            sys.executable,
            "-I",
            "-X",
            "utf8",
            "-m",
            "paperextract",
            "--format",
            "json",
            "--tables",
            "auto",
            str(path),
        ],
        capture_output=True,
        check=False,
        timeout=90,
    )
    assert run.returncode == 0, run.stderr.decode()
    page = json.loads(run.stdout)["pages"][0]
    assert any(["Active", "12.4", "3.2"] in table["rows"] for table in page["tables"])
    assert "Active" in page["text"]
    assert not extract(path).pages[0].tables


def test_coordinates_keep_exponent_signs_separate_from_ordinary_numbers():
    line = {
        "bbox": [10, 10, 90, 24],
        "spans": [
            {"text": "p<10", "origin": [10, 22], "flags": 0, "size": 10},
            {"text": "−", "origin": [42, 18], "flags": 1, "size": 7},
            {"text": "4", "origin": [46, 18], "flags": 1, "size": 7},
        ],
    }
    table = _coordinate_table([line], [1, 1, 100, 60])
    assert table["rows"] == [["p<10⁻⁴"]]
    md = _markdown_table("| Sign | p<10<sup>−4</sup> | −4 |", [0, 0, 20, 20])
    assert md["rows"] == [["Sign", "p<10⁻⁴", "−4"]]
    assert line["spans"][1]["text"] == "−"


def test_long_superscript_does_not_move_the_cell_to_a_different_row():
    def span(text, x, y, flags=0):
        return {"text": text, "origin": [x, y], "flags": flags, "size": 7 if flags else 10}

    lines = [
        {"bbox": [10, 12, 49, 24], "spans": [span("Control", 10, 22)]},
        {"bbox": [60, 8, 92, 24], "spans": [span("10", 60, 22), span("−12", 75, 17, 1)]},
        {"bbox": [110, 12, 138, 24], "spans": [span("150", 110, 22)]},
    ]
    assert _coordinate_table(lines, [0, 0, 150, 30])["rows"] == [["Control", "10⁻¹²", "150"]]
