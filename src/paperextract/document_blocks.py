"""Source positions are one-based. Only the presentation layer adds Markdown."""
import html
import re
from collections.abc import Iterable
from dataclasses import KW_ONLY, dataclass
from itertools import groupby
from math import isfinite
from typing import Literal, get_args


def _positive(value: int) -> None:
    if type(value) is not int or value < 1:
        raise ValueError("Expected a one-based position or positive extent")


@dataclass(frozen=True, slots=True, kw_only=True)
class Source:
    page: int | None = None
    paragraph: int | None = None
    slide: int | None = None
    sheet: str | None = None
    table: int | None = None
    row: int | None = None
    bbox: tuple[float, float, float, float] | None = None

    def __post_init__(self):
        for value in (self.page, self.paragraph, self.slide, self.table, self.row):
            if value is not None:
                _positive(value)
        if self.sheet is not None and (not isinstance(self.sheet, str) or not self.sheet):
            raise ValueError("Missing sheet name")
        if sum(v is not None for v in (self.page, self.slide, self.sheet)) > 1:
            raise ValueError("Conflicting document locations")
        if self.bbox is not None:
            box = self.bbox
            if (not isinstance(box, tuple) or len(box) != 4
                    or not all(type(n) in (float, int) and isfinite(n) for n in box)
                    or box[0] > box[2] or box[1] > box[3]):
                raise ValueError("Invalid source rectangle")


@dataclass(frozen=True, slots=True)
class Cell:
    text: str
    column: int
    _: KW_ONLY
    span: int = 1
    source: Source | None = None

    def __post_init__(self):
        _positive(self.column)
        _positive(self.span)
        if not isinstance(self.text, str) or not isinstance(self.source, (Source, type(None))):
            raise TypeError("Invalid cell")


Kind = Literal["paragraph", "heading", "bullet", "row", "formula", "figure"]
_KINDS = get_args(Kind)


@dataclass(frozen=True, slots=True)
class Block:
    """text is unformatted content. Preserve raw_text separately when text was normalized."""
    kind: Kind
    text: str
    _: KW_ONLY
    source: Source
    level: int = 0
    cells: tuple[Cell, ...] = ()
    raw_text: str | None = None

    def __post_init__(self):
        if self.kind not in _KINDS:
            raise ValueError("Unknown block kind")
        if not isinstance(self.text, str) or not isinstance(self.raw_text, (str, type(None))):
            raise TypeError("Expected text")
        if not isinstance(self.source, Source) or not isinstance(self.cells, tuple):
            raise TypeError("Expected a source and immutable cells")
        if type(self.level) is not int or self.level not in (range(1, 7) if self.kind == "heading" else (0,)):
            raise ValueError("Invalid heading level")
        if self.kind == "row":
            if self.source.row is None:
                raise ValueError("Missing row number")
        elif self.cells:
            raise ValueError("Only rows may contain cells")
        last = 0
        for cell in self.cells:
            if not isinstance(cell, Cell) or cell.column <= last:
                raise ValueError("Overlapping or unordered cells")
            last = cell.column + cell.span - 1


def markdown_cell(text: str) -> str:
    value = html.escape(text or "", quote=False).replace("\\", "\\\\").replace("|", "\\|")
    return re.sub(r"[\r\n]+", "<br>", value)


def _table_key(block: Block):
    if block.kind == "row":
        s = block.source
        return s.page, s.slide, s.sheet, s.table
    return None


def _table(rows: list[Block]):
    # No inference about the first row: a data cell must never become a column label.
    width = max((cell.column + cell.span - 1 for row in rows for cell in row.cells), default=1)
    if width > 16384 or width * len(rows) > 4_000_000:
        raise ValueError("Table is too large to render")
    yield "|  " * width + "|"
    yield "| --- " * width + "|"
    for row in rows:
        values = [""] * width
        for cell in row.cells:
            values[cell.column - 1] = markdown_cell(cell.text)
        yield "| " + " | ".join(values) + " |"


def markdown(blocks: Iterable[Block]) -> str:
    """Render in input order without changing offsets or the stored source values."""
    lines = []
    for key, group in groupby(blocks, _table_key):
        if key is not None:
            if lines and lines[-1]:
                lines.append("")
            lines.extend(_table(list(group)))
            lines.append("")
            continue
        for block in group:
            if block.kind == "heading":
                lines.append("#" * block.level + " " + block.text)
            elif block.kind == "bullet":
                lines.append("- " + block.text)
            else:
                lines.append(block.text)
    return "\n".join(lines).strip("\n")
