"""Check real extractions of fictional papers against answers typed from the printed page.

Comparing two versions of the extractor cannot reveal an error that both share. Here every
answer is a literal: the text a reader sees, its line in the output, and where it was printed.

The papers differ in wording, page size, columns, table design and equations:
  tuning      may guide a change to the extraction rules
  evaluation  is held back; look at it only to see whether that change generalizes
  regression  individual layouts that exposed extraction errors during development

An answer changes only when the drawing of that page changes, never to match an output.
Exit status: 0 if every answer was met, 1 otherwise.
"""

import argparse
import sys
from dataclasses import dataclass
from pathlib import Path

from paperextract import extract

if __package__:
    from .accuracy_cases import PAPERS, REGRESSIONS
else:
    from accuracy_cases import PAPERS, REGRESSIONS

# Points. Fonts pad a line by up to 2 pt; lines are at least 14 pt apart.
TOLERANCE = 3
_SUPERSCRIPT = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")


@dataclass(frozen=True)
class Failure:
    kind: str
    page: int
    detail: str


# Comparison. Nothing below knows about a particular paper.


def _tight(text):
    return "".join((text or "").split())


def _spaced(text):
    return " ".join(text.split())


def _inside(box, area):
    return (
        len(box) == len(area) == 4
        and box[0] < box[2]
        and box[1] < box[3]
        and box[0] >= area[0] - TOLERANCE
        and box[1] >= area[1] - TOLERANCE
        and box[2] <= area[2] + TOLERANCE
        and box[3] <= area[3] + TOLERANCE
    )


def _rounded(box):
    return [round(v, 1) for v in box]


def _segments(text, units):
    """Split the text into indices of recognized units and strings that match none.

    Longer units are taken first, so a short heading inside a paragraph is not a second copy of it.
    """
    parts = [text]
    for i in sorted(range(len(units)), key=lambda i: -len(units[i])):
        split = []
        for part in parts:
            if isinstance(part, int):
                split.append(part)
                continue
            first, *rest = part.split(units[i])
            split.append(first)
            for piece in rest:
                split += [i, piece]
        parts = split
    return [part for part in parts if part != ""]


def check_body(page, passages):
    """Find lost, repeated, displaced and foreign text, ignoring line breaks."""
    found = _segments(_tight(page.text), [_tight(p.text) for p in passages])
    order = [part for part in found if isinstance(part, int)]
    for i, passage in enumerate(passages):
        if i not in order:
            yield "text-missing", passage.text
        elif order.count(i) > 1:
            yield "text-duplicate", f"{order.count(i)} copies: {passage.text}"
    first = list(dict.fromkeys(order))
    if first != sorted(first):
        yield "text-order", "read as " + " > ".join(passages[i].text[:12] for i in first)
    for part in found:
        if isinstance(part, str):
            yield "text-extra", part


def _blocks_forming(page, text):
    """Return the boxes of the consecutive blocks that hold exactly this passage."""
    # Blocks keep the text from before raised digits were restored.
    whole = _tight(text).translate(_SUPERSCRIPT)
    for start in range(len(page.blocks)):
        rest, boxes = whole, []
        for block in page.blocks[start:]:
            part = _tight(block["text"]).translate(_SUPERSCRIPT)
            if not part or not rest.startswith(part):
                break
            rest = rest[len(part) :]
            boxes.append(block["bbox"])
        if boxes and not rest:
            return boxes
    return []


def check_positions(page, start, end, output, passages):
    """A quotation needs its line in the whole output and its place on the physical page."""
    for passage in passages:
        line = start + passage.line - 1
        # The form feed that ends a page precedes the first line of the next one.
        got = output[line - 1].lstrip("\f") if 1 <= line <= min(len(output), end) else ""
        if _spaced(got) != _spaced(passage.text):
            yield "line", f"line {passage.line}: expected {passage.text!r}, got {got!r}"
        if passage.rect is None:
            continue
        boxes = _blocks_forming(page, passage.text)
        if not boxes:
            yield "rect", f"no blocks form {passage.text!r}"
            continue
        left, top, right, bottom = zip(*boxes, strict=True)
        box = min(left), min(top), max(right), max(bottom)
        if not (_inside(box, passage.rect) and _inside(passage.rect, box)):
            yield "rect", f"expected {passage.rect}, got {_rounded(box)}: {passage.text}"


def check_table(table, answer):
    """Check the headings, then each row by its label, so one bad row does not hide the others."""
    cells = [[_spaced(cell or "") for cell in row] for row in table["rows"]]
    boxes = table.get("cell_boxes") or [[]] * len(cells)
    area = (answer.columns[0], answer.top, answer.columns[-1], answer.bands[-1])
    if not _inside(table["bbox"], area) or any(
        box and not _inside(box, table["bbox"]) for row in boxes for box in row
    ):
        yield "table-rect", f"expected all cells within {area}, got {_rounded(table['bbox'])}"
    if table["column_count"] != len(answer.headings):
        yield "table-width", f"expected {len(answer.headings)} columns, got {table['column_count']}"
    heading_rows = table["header_rows"]
    if heading_rows != list(range(len(answer.tiers))) or len(heading_rows) > len(cells):
        yield "table-heading", f"expected {len(answer.tiers)} leading tiers, got rows {heading_rows}"
        heading_rows = [i for i in heading_rows if 0 <= i < len(cells)]
    tiers = [[cell for cell in cells[i] if cell] for i in heading_rows]
    if tiers != answer.tiers:
        yield "table-heading", f"expected heading rows {answer.tiers}, got {tiers}"
    if table["column_headers"] != answer.headings:
        yield "table-heading", f"expected columns {answer.headings}, got {table['column_headers']}"

    data = [(row, boxes[i] if i < len(boxes) else []) for i, row in enumerate(cells) if i not in heading_rows]
    names = [row[0] for row in answer.rows]
    order = [row[0] for row, _ in data if row and row[0] in names]
    if (first := list(dict.fromkeys(order))) != sorted(first, key=names.index):
        yield "table-row-order", f"expected {names}, got {order}"
    for expected, top, bottom in zip(answer.rows, answer.bands[:-1], answer.bands[1:], strict=True):
        match = next((item for item in data if item[0] and item[0][0] == expected[0]), None)
        if match is None:
            yield "table-row-missing", str(expected)
            continue
        data.remove(match)
        row, places = match
        if row != expected:
            # The same values in other columns are attributed to the wrong condition.
            moved = [c for c in row if c] == [c for c in expected if c]
            yield "table-blank" if moved else "table-cell", f"expected {expected}, got {row}"
            continue
        for j, value in enumerate(expected):
            area = (answer.columns[j], top, answer.columns[j + 1], bottom)
            box = places[j] if j < len(places) else None
            if (box is None and value) or (box and not _inside(box, area)):
                got = _rounded(box) if box else None
                yield "table-cell-rect", f"{expected[0]} column {j + 1} {value!r}: expected {area}, got {got}"
    for row, _ in data:
        yield "table-row-extra", str(row)


def check_formula(region, answer):
    if region.get("label") != answer.label:
        yield "formula-label", f"expected ({answer.label}), got ({region.get('label')})"
    box = region["bbox"]
    if not (_inside(answer.ink, box) and _inside(box, answer.area)):
        detail = f"({answer.label}): expected {answer.ink} within {answer.area}, got {_rounded(box)}"
        yield "formula-rect", detail


def _check_regions(kind, regions, answers, check):
    if len(regions) != len(answers):
        yield f"{kind}-count", f"expected {len(answers)}, got {len(regions)}"
    for region, answer in zip(regions, answers, strict=False):
        yield from check(region, answer)


def _check_page(paper, doc, number, span, output):
    page, label, passages = doc.pages[number - 1], paper.labels[number - 1], paper.body[number - 1]
    if (page.number, page.label) != (number, label):
        yield "page-label", f"expected {number} labeled {label!r}, got {page.number} labeled {page.label!r}"
    # These generated PDFs have no damaged glyph maps. Every original text
    # block (including the folio) must be present, in PDF stream order.
    if page.raw_text != "".join(b["text"] for b in page.blocks):
        yield "raw-text", "the block stream does not match the original page"
    margin = "".join(b["text"] for b in page.blocks if b["margin"])
    expected = paper.running_title + label if passages and paper.running_title else ""
    if _tight(margin) != _tight(expected):
        yield "margin", f"expected {expected!r}, got {margin!r}"
    # A blank page is announced. Any other warning means a step failed or was skipped.
    if page.warnings != ([] if passages else ["no-text"]):
        yield "warning", str(page.warnings)
    yield from check_body(page, passages)
    yield from check_positions(page, span["start_line"], span["end_line"], output, passages)
    for kind, regions, answers, check in (
        ("table", page.tables, paper.tables, check_table),
        ("formula", page.formulas, paper.formulas, check_formula),
    ):
        yield from _check_regions(kind, regions, [a for a in answers if a.page == number], check)


def compare(paper, doc):
    """Return every difference between the answers and one extraction."""
    if len(doc.pages) != len(paper.body):
        return [Failure("page-count", 0, f"expected {len(paper.body)}, got {len(doc.pages)}")]
    output = doc.text.split("\n")
    return [
        Failure(kind, number, detail)
        for number, span in enumerate(doc.as_dict()["pages"], 1)
        for kind, detail in _check_page(paper, doc, number, span, output)
    ]


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--set", choices=["all", *PAPERS, "regression"], default="all")
    parser.add_argument(
        "--save", type=Path, metavar="FOLDER", help="write the fictional PDFs to a new folder"
    )
    args = parser.parse_args(argv)
    chosen = {"all": PAPERS | REGRESSIONS, "regression": REGRESSIONS}.get(args.set)
    if chosen is None:
        chosen = {args.set: PAPERS[args.set]}
    if args.save:
        args.save.mkdir(parents=True)
    total = 0
    for name, paper in chosen.items():
        data = paper.draw()
        if args.save:
            (args.save / f"{name}.pdf").write_bytes(data)
        failures = compare(paper, extract(data, tables="auto", formulas="auto"))
        total += len(failures)
        for failure in failures:
            print(f"{name} p{failure.page} {failure.kind}: {failure.detail}")
        passages = [p for page in paper.body for p in page]
        cells = [c for table in paper.tables for row in table.rows for c in row]
        print(
            f"{name}: {len(paper.body)} pages, {len(failures)} failures; "
            f"{len(passages)} passages, {sum(p.rect is not None for p in passages)} quotation boxes, "
            f"{len(paper.formulas)} formulas, {len(cells)} data cells ({cells.count('')} blank)",
            flush=True,
        )
    return int(total > 0)


if __name__ == "__main__":
    # A console code page may lack ² or −. Report the failure instead of stopping on it.
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
