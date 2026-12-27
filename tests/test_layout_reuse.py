"""Page and document scope, result identity and fallback paths of layout reuse."""

import sys
from dataclasses import asdict
from types import SimpleNamespace

import pymupdf as pdf
import pytest

from paperextract import _layout, engine

RAW = [{"group_bbox": (10.001, 20.25, 70, 80), "class_name": "table"}]
SIMPLE = [(10.001, 20.25, 70.0, 80.0, "table")]


@pytest.fixture
def instrument(monkeypatch):
    calls = []
    settings = {"quad": True, "aa": 8, "raw": RAW}

    def infer(page, **kwargs):
        calls.append((page.number, kwargs))
        page.layout_information = settings["raw"] if kwargs.get("return_raw") else ["new"]

    def markdown(doc, *, pages, **options):
        (number,) = pages
        page = doc[number]
        page.get_layout(return_raw=True)
        return [{"metadata": {"page_number": number + 1}, "page_boxes": []}]

    def select(page, chunk, warnings):
        page.get_layout()
        return list(page.layout_information)

    monkeypatch.setitem(sys.modules, "pymupdf4llm", SimpleNamespace(to_markdown=markdown))
    monkeypatch.setattr(_layout, "_SUPPORTED", {pdf.__version__})
    monkeypatch.setattr(pdf.Page, "get_layout", infer, raising=False)
    monkeypatch.setattr(pdf.TOOLS, "unset_quad_corrections", lambda: settings["quad"], raising=False)
    monkeypatch.setattr(pdf.TOOLS, "show_aa_level", lambda: {"graphics": settings["aa"]}, raising=False)
    monkeypatch.setattr(engine, "select_tables", select)
    return calls, settings


def run_layout(doc):
    pages = [SimpleNamespace(tables=[], warnings=[], raw_text="", blocks=[], rotation=0) for _ in doc]
    engine._layout(doc, pages, "all", "off", None)
    return pages


def test_single_reuse_with_no_global_changes(instrument):
    calls, _ = instrument
    before = pdf.Page.get_layout, pdf.Document.load_page
    with pdf.open() as doc:
        doc.new_page()
        doc.new_page()
        results = run_layout(doc)
        assert calls == [(0, {"return_raw": True}), (1, {"return_raw": True})]
        assert [page.tables for page in results] == [SIMPLE, SIMPLE]
        assert "load_page" not in vars(doc)
        assert "get_layout" not in vars(doc[0])
    assert (pdf.Page.get_layout, pdf.Document.load_page) == before


@pytest.mark.parametrize(
    "bad", [None, [()], [{}], [{"group_bbox": [1, 2, float("nan"), 3], "class_name": "table"}]]
)
def test_bad_raw_layout_falls_back(instrument, bad):
    calls, settings = instrument
    settings["raw"] = bad
    with pdf.open() as doc:
        doc.new_page()
        (result,) = run_layout(doc)
    assert calls == [(0, {"return_raw": True}), (0, {})]
    assert result.tables == ["new"]


@pytest.mark.parametrize("failure", ["exception", "wrong-number", "multiple", "version", "quad", "antialias"])
def test_unsafe_reuse_recomputes_and_unhooks(instrument, monkeypatch, failure):
    calls, settings = instrument
    converter = sys.modules["pymupdf4llm"]
    original = converter.to_markdown
    observed = []

    def convert(doc, **options):
        observed.append(doc[0])
        result = original(doc, **options)
        if failure == "exception":
            raise RuntimeError("failure after inference")
        if failure == "wrong-number":
            result[0]["metadata"]["page_number"] = 200
        if failure == "multiple":
            original(doc, **options)
        if failure == "antialias":
            settings["aa"] += 1
        return result

    converter.to_markdown = convert
    if failure == "version":
        monkeypatch.setattr(_layout, "_SUPPORTED", set())
    if failure == "quad":
        settings["quad"] = False
    with pdf.open() as doc:
        doc.new_page()
        (result,) = run_layout(doc)
        assert "load_page" not in vars(doc)
        assert all("get_layout" not in vars(p) for p in observed)
    assert calls[-1] == (0, {})
    assert result.tables == ["new"]
    assert bool(result.warnings) == (failure in ("exception", "wrong-number"))


def test_no_cross_document_or_cross_page_reuse(instrument):
    with pdf.open() as one, pdf.open() as two:
        one.new_page()
        one.new_page()
        two.new_page()
        capture = _layout.PageLayout(one, 0)
        with capture.observe():
            one[0].get_layout(return_raw=True)
            assert "load_page" not in vars(two)
        for page in (one[1], two[0]):
            with capture.for_tables(page):
                page.get_layout()
                assert page.layout_information == ["new"]
        current = one[0]
        with capture.for_tables(current):
            current.get_layout()
            assert current.layout_information == SIMPLE
            current.get_layout()
            assert current.layout_information == ["new"]
        assert "get_layout" not in vars(current)


def test_installed_layout_returns_the_same_boxes_and_table(monkeypatch):
    """Exercise the actual pinned model before admitting another backend version."""
    if pdf.__version__ not in _layout._SUPPORTED:
        pytest.skip("this PyMuPDF version uses the two-pass path")
    pytest.importorskip("pymupdf4llm")
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((43, 69), "Table 1. Example measurements")
        for r in range(12):
            for c in range(5):
                value = f"Group {r}" if not c else f"{r}.{c}"
                page.insert_text((45 + c * 85, 99 + r * 19), value, fontsize=9)
        for r in range(13):
            page.draw_line((40, 84 + r * 19), (465, 84 + r * 19))
        for c in range(6):
            page.draw_line((40 + c * 85, 84), (40 + c * 85, 312))
        data = doc.tobytes()

    calls = []
    original = pdf.Page.get_layout

    def observe(page, **kwargs):
        result = original(page, **kwargs)
        info = page.layout_information
        boxes = _layout._boxes(info) if kwargs.get("return_raw") else [tuple(item) for item in info]
        calls.append(boxes)
        return result

    monkeypatch.setattr(pdf.Page, "get_layout", observe)
    previous = pdf.TOOLS.unset_quad_corrections()
    try:
        pdf.TOOLS.unset_quad_corrections(True)
        with monkeypatch.context() as patch:
            patch.setattr(_layout, "_SUPPORTED", set())
            twice = engine.extract(data, tables="all")
        assert len(calls) == 2 and calls[0] == calls[1]
        expected = calls[0]
        calls.clear()
        once = engine.extract(data, tables="all")
        assert calls == [expected]
        assert once.pages[0].tables and not once.pages[0].warnings
        assert asdict(once) == asdict(twice)
    finally:
        pdf.TOOLS.unset_quad_corrections(previous)
