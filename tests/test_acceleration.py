"""Regression tests for native-page reuse and the optional geometry extension."""

import math
import random
import sys
from dataclasses import asdict
from types import SimpleNamespace

import pymupdf as pdf
import pytest

from paperextract import _spatial, engine, extract, grid, reading, tables


def _paper(text, *, japanese=False):
    with pdf.open() as doc:
        for number, rotation in enumerate((0, 90, 180, 270), 1):
            page = doc.new_page()
            page.insert_text((45, 28), f"{number} / Margin")
            page.insert_text((45, 110), text, fontname="japan" if japanese else "helv")
            page.set_rotation(rotation)
        return doc.tobytes()


@pytest.mark.parametrize("profile", ["native", "reading", "auto"])
def test_one_parse_per_text_mode(monkeypatch, profile):
    data = _paper("この文章を読み取ります。", japanese=True)
    original = pdf.Page.get_textpage
    calls = []

    def count(page, *args, **kwargs):
        calls.append((page.number, kwargs["flags"]))
        return original(page, *args, **kwargs)

    monkeypatch.setattr(pdf.Page, "get_textpage", count)
    pages = extract(data, profile=profile, correct_symbols=False).pages
    assert [p.rotation for p in pages] == [0, 90, 180, 270]
    for i, page in enumerate(pages):
        assert "Margin" in page.raw_text and "Margin" not in page.text
        assert page.blocks[0]["margin"] and not page.blocks[1]["margin"]
        assert "この文章" in page.text
        assert calls.count((i, pdf.TEXTFLAGS_BLOCKS)) == 1
        assert calls.count((i, reading.FLAGS)) == (0 if profile == "native" else 1)


def test_corrected_page_never_replaces_raw_source(monkeypatch):
    original, corrected = _paper("Original"), _paper("Repaired")
    monkeypatch.setattr(engine, "corrected_bytes", lambda doc: (corrected, [], []))
    for page in extract(original, profile="native").pages:
        assert page.text == "Repaired"
        assert "Original" in page.raw_text and "Repaired" not in page.raw_text
        assert page.blocks[1]["text"].strip() == "Repaired"


def test_disabled_and_incompatible_extensions_use_python(monkeypatch):
    monkeypatch.setitem(
        sys.modules, "paperextract_accel", SimpleNamespace(API_VERSION=1, RowIndex=int, Columns=int)
    )
    _spatial.accelerator.cache_clear()
    try:
        assert _spatial.accelerator() is None
        monkeypatch.setenv("PAPEREXTRACT_DISABLE_NATIVE", "1")
        monkeypatch.setitem(
            sys.modules, "paperextract_accel", SimpleNamespace(API_VERSION=2, RowIndex=int, Columns=int)
        )
        _spatial.accelerator.cache_clear()
        assert _spatial.accelerator() is None
    finally:
        _spatial.accelerator.cache_clear()


@pytest.mark.parametrize("backend", ["python", "rust"])
def test_open_bands_preserve_ties_thresholds_and_unsorted_source_order(backend):
    rng = random.Random(217)
    values = [1.0, 2.0, 0.0, -0.0, 1.0, math.nan, math.inf, -math.inf]
    values += [rng.uniform(-300, 500) for _ in range(300)]
    values += [math.nextafter(2.0, 0.0), math.nextafter(2.0, 3.0)]
    if backend == "rust":
        native = _spatial.accelerator()
        if native is None:
            pytest.skip("install the optional accelerator to compare band lookup")
        index = native.RowIndex(values)
    else:
        index = _spatial.PythonRowIndex(values)
    assert index.band(0.0, 1000, 10) is None
    for center in values[:130]:
        for radius in (0, 0.1, 1, 2.5, 9.4, 100.0):
            expected = [i for i, y in enumerate(values) if abs(y - center) < radius]
            assert index.band(center, radius) == expected


def test_no_position_evidence_does_not_invent_subscripts():
    assert engine._stats_order("η² p = .27") == "η² p = .27"


def test_formula_groups_match_full_scan(monkeypatch):
    rows = []
    for i in range(64):
        y = (i * 17 % 64) * 11
        rows.extend(
            [
                reading.Line(10, y, 60, y + 8, "variable", 9, 0, 2 * i),
                reading.Line(61, y, 84, y + 8, "x = y", 9, 0, 2 * i + 1, math=True),
            ]
        )
    with pdf.open() as doc:
        page = doc.new_page()
        with monkeypatch.context() as patch:
            patch.setattr(reading, "row_index", lambda rows: None)
            expected = reading.restore_formulas(page, rows, 9)
        assert len(expected) == 64
        actual = reading.restore_formulas(page, rows, 9)
        assert [asdict(line) for line in actual] == [asdict(line) for line in expected]


def test_superscript_uses_original_intersection_rounding_and_source_order():
    # A cell cutting the middle of this glyph falls on different sides of
    # 50% with a Python float intersection and with MuPDF's PDF coordinates.
    cell = (127.96431855322182, 462.280130929973, 179.52259813853422, 476.0041063572303)
    box = (108.43582795436248, 465.280130929973, 147.49280915208115, 473.0041063572303)
    table = SimpleNamespace(bbox=cell, rows=[SimpleNamespace(cells=[cell])], extract=lambda: [["2"]])
    page = SimpleNamespace(find_tables=lambda **kw: SimpleNamespace(tables=[table]))

    def raised(rect, text):
        return {"bbox": rect, "spans": [{"text": text, "flags": pdf.TEXT_FONT_SUPERSCRIPT}]}

    lines = [raised((0, 0, 10, 10), "2"), raised(cell, "3"), raised(box, "2")]
    (result,) = tables._ruled_tables(page, lines)
    expected = "²" if (pdf.Rect(cell) & pdf.Rect(box)).get_area() > pdf.Rect(box).get_area() * 0.5 else "2"
    assert result["rows"] == [[expected]]
    assert tables._ruled_tables(page, lines[:2])[0]["rows"] == [["2"]]


def test_sparse_column_assignment_preserves_rejections_and_order():
    rng = random.Random(410)
    native = _spatial.accelerator()
    if native is None:
        pytest.skip("install the optional accelerator to compare column assignment")
    for count in (1, 3, 8, 27):
        guides = [(10.0 * i, 10.0 * i + 2, 10.0 * i + 4) for i in range(count)]
        for em in (1.5, 9, 14.75):
            cols = native.Columns(guides, em)
            for _ in range(150):
                spans = []
                for left, _, right in guides:
                    if rng.random() < 0.6:
                        offset = rng.choice([0, 1.55 * em, 0.3 * em, rng.uniform(-8, 8)])
                        spans.append((left + offset, right + offset))
                if rng.random() < 0.1:
                    spans.reverse()
                row = [grid.Piece("1", pdf.Rect(a, 1, b, 3), a, b, 2, em) for a, b in spans]
                assert grid._assign(row, guides, em, cols) == grid._assign(row, guides, em)
    assert native.Columns([(0, 2, 4), (10, 12, 14)], 10).assign([(0, 14)]) == [0]
