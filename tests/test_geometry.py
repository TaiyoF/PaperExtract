"""Geometry lookup, API generation detection, and single-source grid rule checks."""

import builtins
import math
import random
import sys
from types import SimpleNamespace

import pymupdf as pdf
import pytest

from paperextract import _spatial, grid


def _piece(left, right, em=10.0, text="x"):
    return grid.Piece(text, pdf.Rect(left, 1, right, 3), left, right, 2, em)


def _reference_band(values, center, radius, limit=None):
    if not math.isfinite(center) or not radius > 0:
        return []
    hits = [i for i, y in enumerate(values) if math.isfinite(y) and abs(y - center) < radius]
    if limit is not None and len(hits) > limit:
        return None
    return hits


def test_accelerator_generation_detection_and_adapter(monkeypatch):
    monkeypatch.delenv("PAPEREXTRACT_DISABLE_NATIVE", raising=False)
    for bad in (
        SimpleNamespace(API_VERSION=1, RowIndex=_spatial.PythonRowIndex, Columns=object),
        SimpleNamespace(API_VERSION=2, RowIndex=_spatial.PythonRowIndex, Columns=object),
        SimpleNamespace(
            API_VERSION=4, RowIndex=_spatial.PythonRowIndex, GuideIndex=_spatial.PythonGuideIndex
        ),
        SimpleNamespace(API_VERSION=3, RowIndex=_spatial.PythonRowIndex),
        SimpleNamespace(API_VERSION=3, GuideIndex=_spatial.PythonGuideIndex),
    ):
        monkeypatch.setitem(sys.modules, "paperextract_accel", bad)
        _spatial.accelerator.cache_clear()
        try:
            assert _spatial.accelerator() is None
        finally:
            _spatial.accelerator.cache_clear()

    fake = SimpleNamespace(
        __file__="/fake/paperextract_accel.pyd",
        API_VERSION=_spatial.API_VERSION,
        RowIndex=_spatial.PythonRowIndex,
        GuideIndex=_spatial.PythonGuideIndex,
    )
    monkeypatch.setitem(sys.modules, "paperextract_accel", fake)
    _spatial.accelerator.cache_clear()
    try:
        backend = _spatial.accelerator()
        assert backend is not None
        assert backend.__file__ == "/fake/paperextract_accel.pyd"
        assert backend.API_VERSION == 3
        assert backend.RowIndex is _spatial.PythonRowIndex
        assert backend.GuideIndex is _spatial.PythonGuideIndex

        seen = []
        original = grid._select_columns

        def spy(candidates, em):
            seen.append((candidates, em))
            return original(candidates, em)

        monkeypatch.setattr(grid, "_select_columns", spy)
        cols = backend.Columns([(0.0, 2.0, 4.0), (10.0, 12.0, 14.0)], 10.0)
        assert cols.assign([(0.0, 4.0), (10.0, 14.0)]) == [0, 1]
        assert len(seen) == 1

        monkeypatch.setenv("PAPEREXTRACT_DISABLE_NATIVE", "1")
        _spatial.accelerator.cache_clear()
        assert _spatial.accelerator() is None
    finally:
        _spatial.accelerator.cache_clear()


def test_accelerator_handles_import_and_os_errors(monkeypatch):
    monkeypatch.delenv("PAPEREXTRACT_DISABLE_NATIVE", raising=False)
    monkeypatch.delitem(sys.modules, "paperextract_accel", raising=False)
    real_import = builtins.__import__
    for exc_type in (ImportError, OSError):

        def failing_import(name, *args, _exc=exc_type, **kwargs):
            if name == "paperextract_accel":
                raise _exc("unavailable")
            return real_import(name, *args, **kwargs)

        monkeypatch.setattr(builtins, "__import__", failing_import)
        _spatial.accelerator.cache_clear()
        try:
            assert _spatial.accelerator() is None
            assert isinstance(_spatial.row_index([]), _spatial.PythonRowIndex)
            assert isinstance(_spatial.guide_index([]), _spatial.PythonGuideIndex)
        finally:
            _spatial.accelerator.cache_clear()


def test_native_module_exposes_only_geometry_primitives():
    backend = _spatial.accelerator()
    if backend is None:
        pytest.skip("install the optional accelerator to inspect the native module")
    import paperextract_accel

    assert paperextract_accel.API_VERSION == _spatial.API_VERSION == 3
    assert hasattr(paperextract_accel, "RowIndex")
    assert hasattr(paperextract_accel, "GuideIndex")
    assert not hasattr(paperextract_accel, "Columns")
    assert backend.__file__ == paperextract_accel.__file__


@pytest.mark.parametrize("mode", ["python_default", "python_guide_index", "rust_guide_index", "rust_columns"])
def test_sparse_column_rules_migrated_from_rust_and_boundaries(mode):
    guides = [(0.0, 2.0, 4.0), (10.0, 12.0, 14.0), (20.0, 22.0, 24.0)]
    em = 10.0

    def assign(spans, custom_guides=guides, custom_em=em):
        row = [_piece(left, right, custom_em) for left, right in spans]
        if mode == "python_default":
            result = grid._assign(row, custom_guides, custom_em)
        elif mode == "python_guide_index":
            result = grid._assign(row, custom_guides, custom_em, _spatial.PythonGuideIndex(custom_guides))
        else:
            native = _spatial.accelerator()
            if native is None:
                pytest.skip("install the optional accelerator to compare native column assignment")
            if mode == "rust_guide_index":
                result = grid._assign(row, custom_guides, custom_em, native.GuideIndex(custom_guides))
            else:
                cols = native.Columns(custom_guides, custom_em)
                direct = cols.assign(spans)
                result = grid._assign(row, custom_guides, custom_em, cols)
                assert direct == (None if result is None else list(result.keys()))
        return None if result is None else list(result.keys())

    # All five cases migrated from the former Rust Columns.assign unit test.
    assert assign([(0.0, 4.0), (20.0, 24.0)]) == [0, 2]
    assert assign([(20.0, 24.0), (0.0, 4.0)]) is None
    assert assign([(5.0, 9.0)]) is None
    assert assign([(50.0, 54.0)]) is None
    assert assign([(0.0, 14.0)]) == [0]

    # Duplicate column collision is rejected.
    assert assign([(0.0, 4.0), (1.0, 5.0)]) is None

    # Exact tolerance boundary: distance <= 1.55 * em is accepted, strictly greater is rejected.
    limit = 1.55 * em
    assert assign([(20.0 + limit, 24.0 + limit)]) == [2]
    over_left = math.nextafter(20.0 + limit, math.inf)
    over_right = math.nextafter(24.0 + limit, math.inf)
    assert assign([(over_left, over_right)]) is None

    # Ambiguity boundary: only rejected when best > 0.3 * em AND second - best < 0.12 * em.
    # For guides at 0..4 and 6..10, span (3, 7) has best == second == 3.0 == 0.3 * em (accepted).
    close_guides = [(0.0, 2.0, 4.0), (6.0, 8.0, 10.0)]
    assert assign([(3.0, 7.0)], close_guides, em) == [0]
    # Shift right guide so span (3.1, 7.1) has best = 3.1 > 0.3 * em and second = 3.1 (rejected).
    ambiguous_guides = [(0.0, 2.0, 4.0), (6.2, 8.2, 10.2)]
    assert assign([(3.1, 7.1)], ambiguous_guides, em) is None
    # With gap >= 0.12 * em (1.2): best = 3.1, second = 4.3 -> second - best = 1.2 (accepted).
    clear_guides = [(0.0, 2.0, 4.0), (7.4, 9.4, 11.4)]
    assert assign([(3.1, 7.1)], clear_guides, em) == [0]

    # Single guide has no second candidate, so ambiguity never triggers within tolerance.
    assert assign([(5.0, 9.0)], [(0.0, 2.0, 4.0)], em) == [0]

    # Empty rows, empty guides, and NaN coordinates.
    assert assign([]) == []
    assert assign([], [], em) == []
    assert assign([(0.0, 4.0)], [], em) is None
    assert assign([(math.nan, 4.0)]) is None


@pytest.mark.parametrize("backend", ["python", "rust"])
def test_guide_index_nearest_coordinates(backend):
    if backend == "rust":
        native = _spatial.accelerator()
        if native is None:
            pytest.skip("install the optional accelerator to compare GuideIndex")
        make = native.GuideIndex
    else:
        make = _spatial.PythonGuideIndex

    guides = [(10.0, 20.0, 30.0), (100.0, 110.0, 120.0), (50.0, 60.0, 70.0)]
    index = make(guides)
    # Left, center, and right edge matches independently.
    assert index.nearest([(10.0, 18.0)]) == [(0, 0.0, 40.0)]
    assert index.nearest([(15.0, 25.0)]) == [(0, 0.0, 35.0)]
    assert index.nearest([(80.0, 120.0)]) == [(1, 0.0, 30.0)]
    # Exact tie chooses the earlier guide index and records second == best.
    tie_index = make([(0.0, 2.0, 4.0), (10.0, 12.0, 14.0)])
    assert tie_index.nearest([(0.0, 14.0), (5.0, 9.0)]) == [(0, 0.0, 0.0), (0, 5.0, 5.0)]
    # Single guide, empty guides, empty spans, NaN, and overflow to inf.
    assert make([(10.0, 12.0, 14.0)]).nearest([(11.0, 15.0)]) == [(0, 1.0, None)]
    assert make([]).nearest([]) == []
    assert make([]).nearest([(0.0, 4.0)]) == [None]
    assert index.nearest([(math.nan, 4.0), (0.0, math.nan)]) == [None, None]
    assert make([(-1e308, -1e308, -1e308)]).nearest([(1e308, 1e308)]) == [(0, math.inf, None)]


def test_guide_index_python_and_rust_match_on_random_inputs():
    native = _spatial.accelerator()
    if native is None:
        pytest.skip("install the optional accelerator to fuzz GuideIndex")
    rng = random.Random(2026)
    for count in (0, 1, 2, 5, 19):
        guides = []
        for _ in range(count):
            left = rng.uniform(-200, 400)
            width = rng.uniform(0, 40)
            guides.append((left, left + width / 2, left + width))
        py_index = _spatial.PythonGuideIndex(guides)
        rs_index = native.GuideIndex(guides)
        spans = [(rng.uniform(-250, 450), rng.uniform(-250, 450)) for _ in range(120)]
        spans += [(0.0, 0.0), (-0.0, 0.0), (math.nan, 1.0)]
        assert rs_index.nearest(spans) == py_index.nearest(spans)


@pytest.mark.parametrize("backend", ["python", "rust"])
def test_row_index_band_boundary_and_limit_exactness(backend):
    if backend == "rust":
        native = _spatial.accelerator()
        if native is None:
            pytest.skip("install the optional accelerator to check RowIndex boundary limits")
        make = native.RowIndex
    else:
        make = _spatial.PythonRowIndex

    # Exact endpoints (8.0 and 12.0) are outside the open band (8, 12) and must not count toward limit.
    rows = make([8.0, 10.0, 10.0, 12.0])
    assert rows.band(10.0, 2.0, 2) == [1, 2]
    assert rows.band(10.0, 2.0, 1) is None

    # Boundary-only points with limit=0 yield [] rather than None.
    assert make([8.0, 12.0]).band(10.0, 2.0, 0) == []

    # Repeated boundary values must not trip limit or cause quadratic scans.
    many_edges = [8.0] * 25 + [10.0] + [12.0] * 25
    assert make(many_edges).band(10.0, 2.0, 1) == [25]
    assert make(many_edges).band(10.0, 2.0, 0) is None

    # Sub-ULP tiny values near center - radius == 0.0 have abs(y - 100.0) == 100.0 (outside open band).
    tiny = [0.0, 1e-30, 1e-20, 1e-16, 1e-15, 50.0]
    assert make(tiny).band(100.0, 100.0, 1) == [5]
    assert make(tiny).band(100.0, 100.0, 0) is None

    # Floating-point rounding: 10.46 - 10.0 > 0.46 (outside), 100.46 - 100.0 < 0.46 (inside).
    assert make([9.54, 10.46]).band(10.0, 0.46, 0) == []
    assert make([99.54, 100.46]).band(100.0, 0.46, 2) == [0, 1]
    assert make([99.54, 100.46]).band(100.0, 0.46, 1) is None

    # Special float values.
    specials = make([-0.0, 0.0, math.inf, -math.inf, math.nan])
    assert specials.band(0.0, math.inf, 2) == [0, 1]
    assert specials.band(0.0, math.inf, 1) is None
    assert specials.band(0.0, -1.0, 0) == []
    assert specials.band(0.0, math.nan, 0) == []
    assert specials.band(math.inf, 1.0, 0) == []


def test_row_index_band_limit_matches_reference_and_rust_on_random_boundaries():
    rng = random.Random(31415)
    values = [8.0, 10.0, 12.0, 9.54, 10.46, 99.54, 100.46, 0.0, -0.0, math.nan, math.inf, -math.inf]
    values += [rng.choice([8.0, 10.0, 12.0, rng.uniform(-50, 150)]) for _ in range(180)]
    py_index = _spatial.PythonRowIndex(values)
    native = _spatial.accelerator()
    rs_index = native.RowIndex(values) if native is not None else None

    probes = [(10.0, 2.0), (10.0, 0.46), (100.0, 0.46), (0.0, 10.0), (100.0, 100.0)]
    probes += [(rng.uniform(-40, 140), rng.choice([0.0, 0.46, 2.0, 15.0, math.inf])) for _ in range(40)]
    for center, radius in probes:
        exact = _reference_band(values, center, radius)
        count = len(exact)
        for limit in sorted({0, max(0, count - 1), count, count + 1}):
            expected = _reference_band(values, center, radius, limit)
            assert py_index.band(center, radius, limit) == expected
            if rs_index is not None:
                assert rs_index.band(center, radius, limit) == expected


def test_build_grid_standalone_and_native_equivalence(monkeypatch):
    rows = [
        ["Condition", "Mean", "SD", "n"],
        ["Treatment", "14.4", "1.2", "14"],
        ["Control", "12.1", "1.5", "23"],
        ["Long label", "8.4", "", "19"],
        ["continued", "", "", ""],
        ["More", "9.3", "", "22"],
    ]
    with pdf.open() as doc:
        page = doc.new_page()
        for r, row in enumerate(rows):
            y = 100 + (r * 20 if r < 4 else (172 - 100 if r == 4 else 190 - 100))
            for c, val in enumerate(row):
                if val:
                    page.insert_text((50 + c * 90, y), val, fontsize=10)
        raw_lines = [
            line for block in page.get_text("dict", flags=0)["blocks"] for line in block.get("lines", ())
        ]

    display = lambda line: "".join(span["text"] for span in line["spans"]).strip()
    bbox = [40, 80, 390, 210]

    with monkeypatch.context() as patch:
        patch.setenv("PAPEREXTRACT_DISABLE_NATIVE", "1")
        _spatial.accelerator.cache_clear()
        assert _spatial.accelerator() is None
        py_grid = grid.build_grid(raw_lines, bbox, display)
    _spatial.accelerator.cache_clear()

    assert py_grid is not None
    assert py_grid["column_count"] == 4
    assert py_grid["rows"][-2] == ["Long label\ncontinued", "8.4", "", "19"]
    assert py_grid["rows"][-1] == ["More", "9.3", "", "22"]
    assert py_grid["cell_boxes"][-1][2] is None

    if _spatial.accelerator() is not None:
        native_grid = grid.build_grid(raw_lines, bbox, display)
        assert native_grid == py_grid
