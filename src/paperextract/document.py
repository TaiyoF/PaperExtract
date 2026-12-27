"""Data crossing the CLI boundary uses UTF-8, PDF points and physical page numbers."""

from dataclasses import asdict, dataclass, field
from hashlib import sha256

from .document_blocks import markdown_cell as _md_cell

SCHEMA = 1


@dataclass
class Page:
    number: int
    label: str
    width: float
    height: float
    rotation: int
    method: str
    raw_text: str
    text: str
    blocks: list[dict]
    tables: list[dict] = field(default_factory=list)
    formulas: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    review_text: str | None = None
    scan: dict | None = None
    supplements: list[dict] = field(default_factory=list)
    figures: list[dict] | None = None

    def markdown(self):
        # Keep candidates separate: source quotation offsets belong only to text.
        lines = [f"## PDF {self.number}", "", self.text]
        for i, table in enumerate(self.tables, 1):
            rows = table["rows"]
            size = max((len(row) for row in rows), default=0)
            if size:
                lines.extend(["", f"### Table candidate {self.number}.{i}", ""])
                headers = table.get("column_headers", [])
                labels = [" / ".join(str(v) for v in h) for h in headers]
                lines.append(
                    "|"
                    + "|".join(
                        " " + (_md_cell(labels[j]) if j < len(labels) and labels[j] else str(j + 1)) + " "
                        for j in range(size)
                    )
                    + "|"
                )
                lines.append("|" + "---|" * size)
                for n, row in enumerate(rows):
                    if (
                        n in table.get("header_rows", [])
                        and len(row) == size
                        and all((not v or v in labels[j]) for j, v in enumerate(row) if j < len(labels))
                        and len(labels) == size
                    ):
                        continue
                    values = [_md_cell(v) for v in row] + [""] * (size - len(row))
                    lines.append("| " + " | ".join(values) + " |")
        for i, formula in enumerate(self.formulas, 1):
            lines.extend(["", f"### Formula candidate {self.number}.{i}", ""])
            if formula.get("tex"):
                lines.extend([r"\[", formula["tex"], r"\]"])
            else:
                lines.append("PDF region " + str(formula["bbox"]))
        for item in self.supplements:
            if item["kind"] == "section":
                lines.extend(["", "Section match · " + _md_cell(item["heading"])])
            elif item["kind"] == "table":
                lines.extend(
                    [
                        "",
                        "Companion table · " + _md_cell(item["label"] + " " + item["caption"]),
                        f"Matched rows: {len(item['matched_rows'])}. Check: {len(item['check_rows'])}.",
                    ]
                )
            elif item["kind"] == "formula":
                source = item.get("tex") or item.get("symbols", "")
                status = "Unverified companion equation (" + item["label"] + ")"
                if item.get("differences"):
                    status += " · Check " + ", ".join(item["differences"])
                lines.extend(["", status, "", "    " + source.replace("\n", "\n    ")])
        return "\n".join(lines)


@dataclass
class Document:
    sha256: str
    engine: dict
    options: dict
    pages: list[Page]
    corrections: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    schema: int = SCHEMA
    references: list[dict] = field(default_factory=list)

    @property
    def text(self):
        # A trailing LF before each form feed makes the next page start on a new line.
        # Even an empty physical page occupies one line.
        return "".join(page.text.rstrip("\n") + "\n\f" for page in self.pages)

    @property
    def markdown(self):
        return "\n\n".join(page.markdown() for page in self.pages) + "\n"

    @property
    def text_sha256(self):
        return sha256(self.text.encode("utf-8")).hexdigest()

    def as_dict(self):
        result = asdict(self)
        result["text_sha256"] = self.text_sha256
        line = 1
        for page in result["pages"]:
            if page["figures"] is None:
                del page["figures"]  # Existing JSON has no image-candidate field.
            end = line + page["text"].rstrip("\n").count("\n")
            page.update(start_line=line, end_line=end)
            line = end + 1
        return result

    @classmethod
    def from_dict(cls, data):
        data = dict(data)
        digest = data.pop("text_sha256")
        if data.get("schema") != SCHEMA or not data.get("pages"):
            raise ValueError("unsupported or empty extraction")
        pages = []
        for number, item in enumerate(data["pages"], 1):
            if item["number"] != number:
                raise ValueError("invalid page order")
            pages.append(Page(**{k: v for k, v in item.items() if k not in ("start_line", "end_line")}))
        data["pages"] = pages
        result = cls(**data)
        if digest != result.text_sha256:
            raise ValueError("extraction does not match text")
        return result
