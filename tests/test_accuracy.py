"""Extract both fictional papers for real, then damage the results to prove that each check reacts."""

import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

from paperextract import _spatial, prose, reading, tables

pytest.importorskip("pymupdf4llm")

TOOL = Path(__file__).resolve().parents[1] / "tools/check_accuracy.py"
with pytest.MonkeyPatch.context() as patch:
    patch.syspath_prepend(str(TOOL.parent))
    import accuracy_cases as cases
    import check_accuracy as accuracy


def read(paper):
    return accuracy.extract(paper.draw(), tables="auto", formulas="auto")


@pytest.fixture(scope="module")
def readings():
    return {name: read(paper) for name, paper in accuracy.PAPERS.items()}


@pytest.mark.parametrize("name", accuracy.PAPERS)
def test_real_extraction_matches_the_typed_answers(readings, name):
    assert accuracy.compare(accuracy.PAPERS[name], readings[name]) == []


def test_evaluation_shares_no_answers_with_tuning():
    def answers(paper):
        texts = {passage.text for page in paper.body for passage in page}
        cells = {cell for table in paper.tables for row in table.rows for cell in row if "." in cell}
        return texts, cells, {formula.label for formula in paper.formulas}

    tuning, evaluation = map(answers, accuracy.PAPERS.values())
    for ours, held_back in zip(tuning, evaluation, strict=True):
        assert ours and held_back and not ours & held_back


@pytest.mark.parametrize("paper", accuracy.REGRESSIONS.values(), ids=accuracy.REGRESSIONS)
def test_previously_misread_layouts(paper):
    assert accuracy.compare(paper, read(paper)) == []


def test_borders_cannot_move_or_drop_a_value():
    import pymupdf as pdf

    data = accuracy.REGRESSIONS["sparse-rows"].draw()
    with pdf.open(stream=data, filetype="pdf") as doc:
        page = doc[0]
        lines = [l for b in page.get_text("dict", flags=0)["blocks"] for l in b.get("lines", ())]
        (ruled,) = tables._ruled_tables(page, lines)
        inferred = tables._coordinate_table(lines, ruled["bbox"])
        native = tables._key(page.get_text())
    for candidate in (ruled, inferred):
        tables._assess(candidate, native)
    assert tables._preserves_grid(ruled, inferred)
    bad = deepcopy(ruled)
    bad["rows"][1][1] = ""
    assert not tables._preserves_grid(bad, inferred)
    bad = deepcopy(ruled)
    cells = bad["cell_boxes"][1]
    cells[1], cells[2] = cells[2], cells[1]
    assert not tables._preserves_grid(bad, inferred)
    bad = deepcopy(ruled)
    bad["rows"].append([""] * len(bad["rows"][0]))
    assert not tables._preserves_grid(bad, inferred)


def test_sentence_end_needs_independent_evidence_for_the_indent_and_spacing():
    def line(x, y, right, text="別の段落"):
        return reading.Line(x, y, right, y + 10, text, 10, 0, y)

    first = line(50, 50, 240, "最初の文は段の端で終わる。")
    second = line(40, 66, 240, "文が次の行まで続くとき")
    third = line(40, 82, 190)
    another = line(50, 110, 240)
    peers = [first, second, third, another]
    assert prose._continue(first, second, peers)
    assert not prose._continue(first, second, peers[:-1])
    assert not prose._continue(first, second, [first, second, another])
    assert not prose._continue(first, line(50, 66, 240), peers)
    assert not prose._continue(first, line(40, 66, 240, "表1　資料"), peers)


def test_empty_group_and_section_label_do_not_become_column_headers():
    table = {
        "method": "rules",
        "rows": [
            ["", "手がかりあり", None, "", None],
            ["課題", "平均", "SD", "人数", "年齢"],
            ["A群", None, None, None, None],
            ["形", "1.1", "1.4", "3", "20"],
        ],
    }
    tables._annotate(table)
    assert table["header_rows"] == [0, 1]
    assert table["column_headers"] == [
        ["課題"],
        ["手がかりあり", "平均"],
        ["手がかりあり", "SD"],
        ["人数"],
        ["年齢"],
    ]


def test_tight_row_spacing_does_not_move_values_across_blanks():
    # A 9 pt font's line box can extend slightly beyond a 12 pt cell.
    paper = cases.REGRESSIONS["sparse-rows"]
    doc = accuracy.extract(cases._sparse_pdf(step=12), tables="auto")
    (table,) = doc.pages[0].tables
    assert table["rows"][1:] == paper.tables[0].rows


@pytest.mark.parametrize("name", accuracy.PAPERS)
def test_full_document_and_trace_match_across_backends(name, monkeypatch):
    if _spatial.accelerator() is None:
        pytest.skip("requires the optional geometry extension")
    data = accuracy.PAPERS[name].draw()

    def snapshot():
        return accuracy.extract(data, tables="auto", formulas="auto", trace=True).as_dict()

    native = snapshot()
    try:
        with monkeypatch.context() as patch:
            patch.setenv("PAPEREXTRACT_DISABLE_NATIVE", "1")
            _spatial.accelerator.cache_clear()
            assert _spatial.accelerator() is None
            assert snapshot() == native
    finally:
        _spatial.accelerator.cache_clear()


# Each function damages one extraction the way a faulty rule would.


def paragraphs(page):
    return page.text.split("\n\n")


def rewrite(page, parts):
    page.text = "\n\n".join(parts)


def lose_paragraph(doc):
    first, _, *rest = paragraphs(doc.pages[0])
    rewrite(doc.pages[0], [first, *rest])


def lose_character(doc):
    doc.pages[0].text = doc.pages[0].text.replace("調べた", "調べ").replace("比べた", "比べ")


def repeat_paragraph(doc):
    parts = paragraphs(doc.pages[0])
    rewrite(doc.pages[0], [*parts, parts[1]])


def swap_paragraphs(doc):
    first, second, third, *rest = paragraphs(doc.pages[0])
    rewrite(doc.pages[0], [first, third, second, *rest])


def keep_running_header(doc):
    header = next(block["text"] for block in doc.pages[0].blocks if block["margin"])
    rewrite(doc.pages[0], [*paragraphs(doc.pages[0]), header.strip()])


def break_paragraph(doc):
    first, second, *rest = paragraphs(doc.pages[0])
    rewrite(doc.pages[0], [first, second[:20], second[20:], *rest])


def move_to_blank_page(doc):
    blank = next(page for page in doc.pages if not page.text)
    before = doc.pages[blank.number - 2]
    *kept, blank.text = paragraphs(before)
    rewrite(before, kept)


def read_figures_wrongly(doc):
    page = with_table(doc)
    page.text = page.text.replace("24 5", "24 6").replace("71.3", "77.3")


def join_numeric_cells(doc):
    page = with_table(doc)
    page.text = page.text.replace("24 512.4", "24512.4").replace("71.3 9.8", "71.39.8")


def join_table_rows(doc):
    page = with_table(doc)
    page.text = page.text.replace("\n\n", " ")


def join_note_to_next_paragraph(doc):
    page = with_table(doc)
    page.text = " ".join(page.text.rsplit("\n\n", 1))


def erase_source(doc):
    doc.pages[0].raw_text = ""


def erase_numeric_block(doc):
    page = with_table(doc)
    page.blocks.remove(next(b for b in page.blocks if "512.4" in b["text"] or "71.3" in b["text"]))


def invert_margin(doc):
    doc.pages[0].blocks[0]["margin"] = False


def skip_blank_page(doc):
    doc.pages = [page for page in doc.pages if page.text]


def number_pages_as_printed(doc):
    for page in doc.pages:
        page.number = int(page.label)


def lose_page_label(doc):
    doc.pages[-1].label = ""


def fall_back_silently(doc):
    doc.pages[0].warnings.append("reading: TypeError")


def shift_blocks(doc):
    for block in doc.pages[0].blocks:
        block["bbox"] = [v + 16 * (i % 2) for i, v in enumerate(block["bbox"])]


def with_table(doc):
    return next(page for page in doc.pages if page.tables)


def table_rows(doc):
    """The rows and boxes of the only table, with the index of its first data row."""
    (table,) = with_table(doc).tables
    return table["rows"], table["cell_boxes"], len(table["header_rows"])


def add_blank_row(doc):
    rows, boxes, _ = table_rows(doc)
    rows.append([""] * len(rows[-1]))
    boxes.append([None] * len(rows[-1]))


def repeat_row(doc):
    rows, boxes, first = table_rows(doc)
    rows.insert(first, list(rows[first]))
    boxes.insert(first, list(boxes[first]))


def lose_row(doc):
    rows, boxes, _ = table_rows(doc)
    del rows[-1], boxes[-1]


def swap_rows(doc):
    for values in table_rows(doc)[:2]:
        values[-2:] = reversed(values[-2:])


def sparse_row(doc):
    rows, _, first = table_rows(doc)
    return next(row for row in rows[first:] if "" in row[1:-1])


def close_up_blank(doc):
    sparse_row(doc).remove("")


def shift_values_into_blank(doc):
    row = sparse_row(doc)
    row.remove("")
    row.append("")


def fill_blank(doc):
    row = sparse_row(doc)
    row[row.index("")] = "0.0"


def misread_digit(doc):
    rows, _, first = table_rows(doc)
    rows[first][2] = rows[first][2][:-1] + "9"


def split_digit(doc):
    rows, _, first = table_rows(doc)
    rows[first][1] = " ".join(rows[first][1])


def flatten_heading(doc):
    (table,) = with_table(doc).tables
    table["column_headers"] = [labels[-1:] for labels in table["column_headers"]]


def exchange_groups(doc):
    (table,) = with_table(doc).tables
    heads = table["column_headers"]
    heads[1], heads[-1] = [heads[-1][0], heads[1][1]], [heads[1][0], heads[-1][1]]


def add_heading_row(doc):
    (table,) = with_table(doc).tables
    table["rows"].insert(0, ["表"])
    table["cell_boxes"].insert(0, [None])
    table["header_rows"] = [0, *(i + 1 for i in table["header_rows"])]


def shift_cell_boxes(doc):
    _, boxes, first = table_rows(doc)
    boxes[first] = [*boxes[first][1:], boxes[first][0]]


def truncate_cell_boxes(doc):
    del table_rows(doc)[1][-1]


def shift_table(doc):
    with_table(doc).tables[0]["bbox"][0] += 50


def wrong_column_count(doc):
    with_table(doc).tables[0]["column_count"] -= 1


def invalid_header_index(doc):
    with_table(doc).tables[0]["header_rows"].append(-1)


def lose_cell_box(doc):
    _, boxes, first = table_rows(doc)
    boxes[first][1] = None


def lose_table(doc):
    with_table(doc).tables.clear()


def repeat_table(doc):
    page = with_table(doc)
    page.tables.append(page.tables[0])


def with_formulas(doc):
    return next(page for page in doc.pages if page.formulas)


def lose_formula(doc):
    del with_formulas(doc).formulas[-1]


def exchange_equation_numbers(doc):
    first, second = with_formulas(doc).formulas
    first["label"], second["label"] = second["label"], first["label"]


def cut_formula(doc):
    box = with_formulas(doc).formulas[0]["bbox"]
    box[0] += 15


def spread_formula(doc):
    with_formulas(doc).formulas[0]["bbox"][1] -= 40


def lose_fraction(doc):
    page = with_formulas(doc)
    page.text = page.text.replace(r"\frac", "")


def lose_exponent(doc):
    page = next(p for p in doc.pages if "²" in p.text)
    page.text = page.text.replace("²", "2")


DAMAGE = {
    lose_paragraph: {"text-missing", "line"},
    lose_character: {"text-missing", "text-extra", "line"},
    repeat_paragraph: {"text-duplicate"},
    swap_paragraphs: {"text-order", "line"},
    keep_running_header: {"text-extra"},
    break_paragraph: {"line"},
    move_to_blank_page: {"text-missing", "text-extra", "line"},
    read_figures_wrongly: {"text-missing", "text-extra", "line"},
    join_numeric_cells: {"line"},
    join_table_rows: {"line"},
    join_note_to_next_paragraph: {"line"},
    erase_source: {"raw-text"},
    erase_numeric_block: {"raw-text"},
    invert_margin: {"margin"},
    skip_blank_page: {"page-count"},
    number_pages_as_printed: {"page-label"},
    lose_page_label: {"page-label"},
    fall_back_silently: {"warning"},
    shift_blocks: {"rect"},
    add_blank_row: {"table-row-extra"},
    repeat_row: {"table-row-extra"},
    lose_row: {"table-row-missing"},
    swap_rows: {"table-row-order"},
    close_up_blank: {"table-blank"},
    shift_values_into_blank: {"table-blank"},
    fill_blank: {"table-cell"},
    misread_digit: {"table-cell"},
    split_digit: {"table-cell"},
    flatten_heading: {"table-heading"},
    exchange_groups: {"table-heading"},
    add_heading_row: {"table-heading"},
    shift_cell_boxes: {"table-cell-rect"},
    truncate_cell_boxes: {"table-cell-rect"},
    shift_table: {"table-rect"},
    wrong_column_count: {"table-width"},
    invalid_header_index: {"table-heading"},
    lose_cell_box: {"table-cell-rect"},
    lose_table: {"table-count"},
    repeat_table: {"table-count"},
    lose_formula: {"formula-count"},
    exchange_equation_numbers: {"formula-label"},
    cut_formula: {"formula-rect"},
    spread_formula: {"formula-rect"},
    lose_fraction: {"text-missing", "text-extra", "line"},
    lose_exponent: {"text-missing", "text-extra", "line"},
}


@pytest.mark.parametrize("name", accuracy.PAPERS)
@pytest.mark.parametrize("damage", DAMAGE, ids=lambda function: function.__name__)
def test_each_kind_of_damage_is_named(readings, name, damage):
    doc = deepcopy(readings[name])
    damage(doc)
    assert doc != readings[name]
    assert {failure.kind for failure in accuracy.compare(accuracy.PAPERS[name], doc)} == DAMAGE[damage]


def test_status_reports_both_papers(readings, monkeypatch, capsys):
    monkeypatch.setattr(accuracy, "REGRESSIONS", {})
    results = iter(readings.values())
    monkeypatch.setattr(accuracy, "extract", lambda data, **options: next(results))
    assert accuracy.main([]) == 0
    output = capsys.readouterr().out
    assert "tuning: 4 pages, 0 failures" in output and "evaluation: 6 pages, 0 failures" in output

    # One damaged paper is enough, and the other is still checked.
    damaged = deepcopy(readings["tuning"])
    close_up_blank(damaged)
    results = iter([damaged, readings["evaluation"]])
    assert accuracy.main([]) == 1
    output = capsys.readouterr().out
    assert "tuning p4 table-blank" in output and "evaluation: 6 pages, 0 failures" in output


def test_process_exits_with_an_error_after_a_damaged_extraction():
    program = """
import runpy, sys
from pathlib import Path
import paperextract

extract = paperextract.extract

def lose_text(*args, **options):
    doc = extract(*args, **options)
    doc.pages[0].text = doc.pages[0].text[:-10]
    return doc

paperextract.extract = lose_text
sys.path.insert(0, str(Path(sys.argv[1]).parent))
sys.argv = [sys.argv[1], "--set", "evaluation"]
runpy.run_path(sys.argv[0], run_name="__main__")
"""
    command = [sys.executable, "-B", "-X", "utf8", "-c", program, str(TOOL)]
    run = subprocess.run(command, capture_output=True, encoding="utf8", check=False, timeout=120)
    assert run.returncode == 1, run.stderr
    assert "evaluation p1 text-missing" in run.stdout and "Traceback" not in run.stderr
