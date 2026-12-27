"""The shared representation must keep evidence and layout separate from formatting."""
import pytest

from paperextract.document_blocks import Block, Cell, Source, markdown, markdown_cell


def test_source_and_original_text_survive_formatting():
    loc = Source(page=4, bbox=(10, 20, 35, 50))
    title = Block("heading", "Plan", level=2, source=loc, raw_text="P lan")
    assert markdown(iter([title, Block("bullet", "One", source=loc)])) == "## Plan\n- One"
    assert title.raw_text == "P lan"
    assert title.source.bbox == (10, 20, 35, 50)
    with pytest.raises(AttributeError):
        title.text = "changed"


def test_columns_and_merged_headings_are_not_shifted():
    a = Block("row", "", source=Source(sheet="A", row=1), cells=(Cell("A|B", 1, span=3),))
    b = Block("row", "", source=Source(sheet="A", row=2), cells=(Cell("0012", 1), Cell("3\n<4", 3)))
    c = Block("row", "", source=Source(sheet="B", row=1), cells=(Cell("end", 1),))
    lines = markdown([a, b, c]).splitlines()
    assert lines[2:4] == [r"| A\|B |  |  |", "| 0012 |  | 3<br>&lt;4 |"]
    assert lines[-2:] == ["| --- |", "| end |"]
    assert b.cells[1].text == "3\n<4"
    assert markdown_cell("x\\|y") == r"x\\\|y"


@pytest.mark.parametrize("make", [
    lambda: Source(page=0),
    lambda: Source(slide=True),
    lambda: Source(page=1, sheet="A"),
    lambda: Source(bbox=(0, 0, float("nan"), 4)),
    lambda: Source(bbox=(2, 0, 1, 1)),
    lambda: Cell("a", 1, span=0),
    lambda: Block("row", "", source=Source(page=1)),
    lambda: Block("row", "", source=Source(row=1), cells=(Cell("a", 1, span=2), Cell("b", 2))),
    lambda: Block("heading", "a", level=7, source=Source(paragraph=1)),
    lambda: Block("paragraph", "a", cells=(Cell("x", 1),), source=Source(page=1)),
    lambda: markdown([Block("row", "", source=Source(row=1), cells=(Cell("", 10**9),))]),
])
def test_invalid_layout_is_rejected(make):
    with pytest.raises(ValueError):
        make()
