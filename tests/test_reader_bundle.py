"""A consumer can still vendor just the three API 1 modules."""

import importlib
import shutil
import sys
from pathlib import Path

import pymupdf as pdf

import paperextract
from paperextract.reading import Line


def test_api_1_without_the_extractor_or_accelerator(tmp_path, monkeypatch):
    assert paperextract.READING_API == 1
    package = tmp_path / "bundled_reader"
    package.mkdir()
    for name in ("paper_math", "reading_order", "formula_layout"):
        shutil.copyfile(Path(paperextract.__file__).with_name(name + ".py"), package / (name + ".py"))

    # The calling reader supplies its own line objects and traversal. Hide every
    # module of the installed package, including any already loaded by pytest.
    monkeypatch.syspath_prepend(str(tmp_path))
    for name in list(sys.modules) + ["paperextract_accel"]:
        if name.split(".")[0] in ("paperextract", "paperextract_accel"):
            monkeypatch.setitem(sys.modules, name, None)
    math = importlib.import_module("bundled_reader.paper_math")
    order = importlib.import_module("bundled_reader.reading_order")
    layout = importlib.import_module("bundled_reader.formula_layout")

    def displays(rows):
        for i, row in enumerate(rows):
            yield row, iter(rows[i:])

    def restore(page, rows, em):
        return layout.reconstruct(page, rows, em, display_rows=displays)

    marks = [
        Line(20, 40, 50, 50, "∑^{n}", 10, 0, 0, ranges=((0, 5),)),
        Line(51, 40, 90, 52, "_{i} x", 10, 0, 1, ranges=((0, 4), (5, 6))),
    ]
    (combined,) = math.combine_limits(marks)
    assert combined.text == "∑^{n}_{i} x" and combined.ranges == ((0, 9), (10, 11))
    with pdf.open() as doc:
        page = doc.new_page()
        rows = [
            Line(40, 60, 110, 70, "Contents", 10, 0, 0),
            *[Line(40, 90 + 20 * i, 490, 100 + 20 * i, f"Chapter {i} .... {i}", 10, 0, i) for i in (1, 2, 3)],
        ]
        groups, toc = [], {}
        text = order.assemble_paragraphs(page, rows, groups, toc, restore)
        assert text == "Contents\n\nChapter 1 1\n\nChapter 2 2\n\nChapter 3 3"
        assert groups == [[r] for r in rows]
        assert [toc[i]["folio"] for i in (1, 2, 3)] == ["1", "2", "3"]
        formula = Line(40, 50, 110, 60, "x = y", 10, 0, 4, math=True)
        (display,) = restore(page, [formula], 10)
        assert display.equation and display.text == "x = y"
