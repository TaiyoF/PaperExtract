"""Regression examples for spatially ambiguous numbers and adjacent labels."""

import pymupdf as pdf

from paperextract.engine import _stats_order
from paperextract.tables import _coordinate_table, _separate_stubs, _split_regions, select_tables
from paperextract.winansi import SYMBOLS


def _span(value, x, y, size=8):
    return {
        "text": value,
        "bbox": [x, y - size, x + len(value) * 3, y + 2],
        "origin": [x, y],
        "size": size,
        "flags": 0,
    }


def _line(*spans):
    box = pdf.Rect(spans[0]["bbox"])
    for span in spans[1:]:
        box |= pdf.Rect(span["bbox"])
    return {"bbox": list(box), "spans": spans, "dir": (1, 0)}


def test_neighbors_must_have_repeated_decimal_positions():
    lines = []
    for i in range(4):
        y = 40 + 20 * i
        lines.append(_line(_span(f"Measure {i}", 15, y)))
        for x in [80, 140, 200]:
            lines.append(_line(_span("0.102", x, y), _span(" ", x + 15, y), _span("0.001", x + 22, y)))
    grid = _coordinate_table(lines, [1, 1, 268, 125])
    assert grid["column_count"] == 7
    assert grid["rows"][2] == ["Measure 2"] + ["0.102", "0.001"] * 3
    assert grid["cell_boxes"][1][1][2] < grid["cell_boxes"][1][2][0]
    # Do not split an isolated string on a single line.
    isolated = _coordinate_table(lines[:4], [1, 1, 268, 125])
    assert isolated["rows"] == [["Measure 0"] + ["0.102 0.001"] * 3]


def test_inline_superscript_in_result_keeps_one_cell_and_position():
    lines = [
        _line(_span("Mean", 10, 40)),
        _line(_span("23", 75, 40)),
        _line(_span("Test η", 100, 40), _span("p", 118, 42, 5.6)),
        _line(_span("2", 121, 36, 5.6), _span(" = .12", 124, 40)),
    ]
    table = _coordinate_table(lines, [0, 5, 220, 72])
    assert table["rows"] == [["Mean", "23", "Test ηp² = .12"]]
    assert table["cell_boxes"][0][2][2] > 135


def test_group_and_condition_stubs_require_multiple_independent_rows():
    table = {
        "method": "coordinates",
        "column_count": 4,
        "rows": [["Time", "low", "12.15", "10.75"], ["Error", "low", "0.05", "0.08"]],
    }
    other = {"rows": [["Time<br>low", "12.15", "10.75"]]}
    assert not _separate_stubs(table, other)
    other["rows"].append(["Error\nlow", "0.05", "0.08"])
    assert _separate_stubs(table, other)


def test_continuation_requires_words_or_a_range_not_just_an_indented_value():
    lines = []
    for i in range(3):
        y = 45 + i * 27
        for x, s in [(12, "Measure"), (68, "Yes"), (117, "Observed"), (170, "No")]:
            lines.append(_line(_span(s, x, y)))
        lines.append(_line(_span("(21 SD) at maximum" if i == 0 else "29.5", 117, y + 10)))
    rows = _coordinate_table(lines, [2, 12, 250, 116])["rows"]
    assert rows[0][2] == "Observed\n(21 SD) at maximum"
    assert ["29.5"] in rows


def test_caption_next_to_the_grid_is_excluded_only_with_a_rule():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((33, 101), "Table 2", fontsize=9)
        page.insert_text((33, 113), "The handling of the two conditions", fontsize=8)
        lines = [
            line for block in page.get_text("dict", flags=0)["blocks"] for line in block.get("lines", [])
        ]
        region = [30, 30, 520, 190]
        assert _split_regions(lines, region, page)[1][0] == 30
        page.draw_line((210, 96), (520, 96))
        area = _split_regions(lines, region, page)[1]
        assert area[0] >= 209 and area[1] <= 97


def test_stacked_subscript_requires_x_and_y_evidence():
    spans = [_span("η", 10, 45, 10), _span("2", 17, 41, 7), _span("p", 17, 48, 7)]
    details = {3: {"lines": [_line(*spans)]}}
    raw = "η²\np = .34"
    assert _stats_order(raw, details) == "ηₚ² = .34"
    spans[-1]["origin"] = [120, 62]
    assert _stats_order(raw, details) == raw


def test_printed_digit_is_not_a_global_replacement():
    assert SYMBOLS["AdvPi1"]["six"][:2] == ("36", "×")
    assert SYMBOLS["AdvP3D3256"]["six"][:2] == ("36", "±")
    assert SYMBOLS["AdvPi1"]["six"][2] != SYMBOLS["AdvP3D3256"]["six"][2]
    assert all(
        len(h) == 64 and len(s) == 1 and 0 <= int(code, 16) <= 255
        for mapping in SYMBOLS.values()
        for code, s, h in mapping.values()
    )


def test_vector_fallback_requires_a_caption_and_numeric_grid(monkeypatch):
    from paperextract import tables

    with pdf.open() as doc:
        page = doc.new_page()
        for i in range(4):
            page.draw_line((65 + 80 * i, 80), (65 + 80 * i, 146))
            page.draw_line((65, 80 + i * 22), (305, 80 + i * 22))
        for i, line in enumerate(
            [["Condition", "Average", "SD"], ["Control", "33.42", "1.20"], ["Active", "12.41", "0.55"]]
        ):
            for j, value in enumerate(line):
                page.insert_text((70 + 80 * j, 94 + i * 22), value, fontsize=9)
        monkeypatch.setattr(tables, "_ruled_tables", lambda *_: [])
        assert not select_tables(page, {}, [])
        page.insert_text((65, 164), "Table 2. Descriptive statistics.")
        (table,) = select_tables(page, {}, [])
        assert table["region_source"] == "vector-borders"
        assert table["rows"][1] == ["Control", "33.42", "1.20"]
        assert table["column_headers"] == [["Condition"], ["Average"], ["SD"]]


def test_missing_layout_keeps_bordered_tables_and_the_text_layer(monkeypatch):
    import sys

    from paperextract import extract

    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((35, 63), "Table 1. Measurements")
        for i in range(4):
            page.draw_line((35 + i * 92, 78), (35 + i * 92, 153))
            page.draw_line((35, 78 + i * 25), (311, 78 + i * 25))
        for i, row in enumerate(
            [["Group", "N", "Rate"], ["Control", "20", "0.2"], ["Intervention", "25", "0.7"]]
        ):
            for j, s in enumerate(row):
                page.insert_text((39 + j * 92, 94 + i * 25), s)
        data = doc.tobytes()
    monkeypatch.setitem(sys.modules, "pymupdf4llm", None)
    got = extract(data, tables="auto").pages[0]
    assert ["Intervention", "25", "0.7"] in got.tables[0]["rows"]
    assert any(w.startswith("layout-unavailable") for w in got.warnings)
    assert "Intervention" in got.text


def test_scanned_columns_read_rowwise_without_joining_parallel_paragraphs():
    from paperextract.scans import _order_table_lines

    prose = [
        {"bbox": [x, y, x + 225, y + 9], "text": "A conventional column of prose, page 1."}
        for x in [32, 285]
        for y in [310, 325, 340, 355, 370]
    ]
    grid = [
        {"bbox": [x, y, x + 32, y + 9], "text": f"{j}.{i}"}
        for i, x in enumerate([32, 130, 220, 310, 420])
        for j, y in enumerate([30, 45, 60, 75, 90])
    ]
    original = grid + prose
    got = _order_table_lines(original)
    assert len(got) == len(original) and {id(s) for s in got} == {id(s) for s in original}
    assert got[:5] == grid[::5]
    assert got[-len(prose) :] == prose
    assert _order_table_lines(prose) == prose
    assert _order_table_lines(got) == got


def test_wide_table_above_japanese_columns_keeps_all_cells_before_the_body():
    from paperextract import extract
    from paperextract.tables import _annotate

    with pdf.open() as d:
        p = d.new_page()
        p.insert_text((230, 40), "Table 1")
        p.insert_text((165, 62), "参加者群ごとの結果", fontname="japan")
        for i in range(4):
            for j, v in enumerate(["Group", "1.01", "2.02", "3.03", "4.04", "5.05"]):
                p.insert_text((40 + j * 94, 86 + i * 15), v, fontsize=9)
        for x in [40, 310]:
            for i in range(6):
                p.insert_text((x, 210 + i * 15), "このあとに続く文章は二段組みです。", fontname="japan")
        native = extract(d.tobytes()).pages[0]
    row = "Group\t1.01\t2.02\t3.03\t4.04\t5.05"
    assert native.text.count(row) == 4
    assert native.text.rindex(row) < native.text.index("このあとに")
    assert native.text.count("このあとに") == 12
    table = {
        "rows": [
            ["", "1 セッション", "", "2 セッション", ""],
            ["項目", "M", "SD", "M", "SD"],
            ["統制", "3", "1", "4", "2"],
        ]
    }
    _annotate(table)
    assert table["column_headers"] == [
        ["項目"],
        ["1 セッション", "M"],
        ["1 セッション", "SD"],
        ["2 セッション", "M"],
        ["2 セッション", "SD"],
    ]


def test_invalid_actualtext_must_not_turn_different_notes_into_the_same_digit():
    from paperextract import extract

    with pdf.open() as d:
        p = d.new_page()
        for n, x in enumerate(["4", "8"]):
            y = 65 + n * 30
            p.insert_text((42, y), "文章", fontname="japan", fontsize=10)
            p.insert_text((62, y - 5), x, fontsize=6)
            stream = p.get_contents()[-1]
            d.update_stream(
                stream, b"/Span << /ActualText <FEFF0004> >> BDC\n" + d.xref_stream(stream) + b"\nEMC\n"
            )
            p.insert_text((66, y), "を読んでください。", fontname="japan", fontsize=10)
        pg = extract(d.tobytes()).pages[0]
    assert pg.raw_text.count("\x04") == 2
    assert "文章⁴を" in pg.text and "文章⁸を" in pg.text
