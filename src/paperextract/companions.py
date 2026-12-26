"""Offline, explicit comparison with publisher or author sources.

Companions can corroborate or contradict the PDF. Never use them to supply an
unlocated quote, rewrite PDF text, fetch includes, or execute TeX/HTML.
"""

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from hashlib import sha256
from html.parser import HTMLParser
from pathlib import Path
from xml.etree import ElementTree as ET

from .mathcheck import differences
from .tables import _EXPONENTS

_DOI = re.compile(r"(?<![\d.])10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", re.IGNORECASE)
_REFERENCES = re.compile(
    r"(?im)^[ \t]*(?:\d+\.?[ \t]+)?(?:references?(?:\s+and\s+notes)?|bibliography|"
    r"literature cited|works cited|参[ \t]*考[ \t]*文[ \t]*献|引用文献|文献)[ \t]*[.:：]?[ \t]*$"
)
_MAX_BYTES = 24 * 1024 * 1024


@dataclass
class _Source:
    kind: str
    title: str = ""
    doi: str = ""
    paras: list = field(default_factory=list)
    tables: list = field(default_factory=list)
    formulas: list = field(default_factory=list)


def _doi(s):
    m = _DOI.search(s)
    value = m[0].casefold().rstrip(".,;:") if m else ""
    while value.endswith(")") and value.count(")") > value.count("("):
        value = value[:-1]
    return value


def _compact(s):
    return "".join(c for c in unicodedata.normalize("NFKC", s).casefold() if c.isalnum())


def _num(s):
    m = re.fullmatch(r"[\s(（]*([A-Za-z]?\d{1,4}[a-z]?)[\s)）.]*", s)
    return m[1].lower() if m else ""


def _text(node):
    return " ".join("".join(node.itertext()).split()) if node is not None else ""


def _cell_text(node):
    # Preserve typographic evidence before any Unicode compatibility normalization.
    parts = [node.text or ""]
    for child in node:
        value = _cell_text(child)
        if child.tag == "break":
            value = "\n"
        elif child.tag == "sup":
            value = value.translate(_EXPONENTS)
        elif child.tag == "sub" and value:
            value = "_{" + value + "}"
        parts.extend([value, child.tail or ""])
    return "".join(parts).strip()


def _paragraph(node):
    # Do not let nested floats or multiple MathML/TeX representations vote
    # against a match between the actual prose of the two editions.
    pieces = [node.text or ""]
    for child in node:
        if child.tag not in (
            "table-wrap",
            "fig",
            "disp-formula",
            "inline-formula",
            "math",
            "fn",
            "supplementary-material",
            "alternatives",
            "xref",
            "ref-list",
        ):
            pieces.append(_paragraph(child))
        pieces.append(child.tail or "")
    return "".join(pieces)


def _math(node):
    # Serialize a narrow subset of content/structure only. Ignore XML attributes,
    # script attachments, foreign objects and links.
    math = node.find(".//math")
    if math is None:
        return {}
    allowed = {
        "math",
        "mrow",
        "mi",
        "mn",
        "mo",
        "mfrac",
        "msqrt",
        "mroot",
        "msub",
        "msup",
        "msubsup",
        "mtext",
        "munder",
        "mover",
        "munderover",
        "mtable",
        "mtr",
        "mtd",
        "mfenced",
        "semantics",
        "mstyle",
        "mpadded",
        "menclose",
        "mspace",
    }

    def clean(t):
        dest = ET.Element(t.tag)
        dest.text = t.text
        for child in t:
            if child.tag in allowed:
                c = clean(child)
                c.tail = child.tail
                dest.append(c)
        return dest

    safe = clean(math)
    return {"mathml": ET.tostring(safe, encoding="unicode"), "symbols": _text(safe)}


def _tex_formula(value):
    if r"\begin{document}" in value:
        value = value.split(r"\begin{document}", 1)[1].split(r"\end{document}", 1)[0]
    return value.strip().strip("$").strip()[:8000]


def _xml(data):
    from defusedxml import ElementTree as SafeET

    root = SafeET.fromstring(data, forbid_entities=True, forbid_external=True)
    for n in root.iter():
        n.tag = n.tag.rsplit("}", 1)[-1]
    body = root.find("body")
    if root.tag != "article" or body is None:
        raise ValueError("Expected a JATS article with its own body")
    src = _Source(
        "jats",
        _text(root.find("./front/article-meta/title-group/article-title")),
        _doi(_text(root.find('./front/article-meta/article-id[@pub-id-type="doi"]'))),
    )

    def visit(node, heading):
        for child in node:
            if child.tag in (
                "ref-list",
                "sub-article",
                "fig",
                "fn",
                "supplementary-material",
                "table-wrap-foot",
            ):
                continue
            if child.tag == "sec":
                visit(child, _text(child.find("title"))[:250] or heading)
            elif child.tag == "table-wrap":
                table = child.find(".//table")
                if table is None:
                    continue

                def cells(row):
                    return [_cell_text(c) for c in row if c.tag in ("td", "th")]

                src.tables.append(
                    {
                        "label": _text(child.find("label")),
                        "caption": _text(child.find("caption"))[:500],
                        "headers": [cells(r) for r in table.findall("./thead/tr")],
                        "rows": [cells(r) for r in table.findall("./tbody/tr")],
                    }
                )
            elif child.tag == "disp-formula":
                eq = _math(child)
                tex = _tex_formula(_text(child.find(".//tex-math")))
                if tex:
                    eq["tex"] = tex
                if eq:
                    src.formulas.append(dict(label=_num(_text(child.find("label"))), heading=heading, **eq))
            elif child.tag == "p":
                text = " ".join(_paragraph(child).split())
                if text:
                    src.paras.append((heading, text))
                # Some publishers put display formulas and floats inside a paragraph.
                visit(child, heading)
            elif child.tag not in ("math", "inline-formula", "alternatives"):
                visit(child, heading)

    visit(body, "")
    return src


class _HTML(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.src = _Source("html")
        self.skip = 0
        self.field = None
        self.buf = []
        self.header = ""
        self.table = None
        self.head = False
        self.row = None
        self.script = None

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "nav", "aside", "footer", "noscript", "iframe"):
            self.skip += 1
        if self.skip:
            return
        attrs = dict(attrs)
        if tag == "meta":
            name = (attrs.get("name") or "").lower()
            text = attrs.get("content") or ""
            if name in ("citation_doi", "dc.identifier"):
                self.src.doi = _doi(text) or self.src.doi
            if name == "citation_title":
                self.src.title = text
        if tag == "table":
            self.table = {"headers": [], "rows": [], "label": "", "caption": ""}
        if tag == "thead":
            self.head = True
        if tag == "tr":
            self.row = []
        if tag in ("h1", "h2", "h3", "title", "p", "td", "th", "caption"):
            self.field = tag
            self.buf = []
        if tag == "br":
            self.buf.append(" ")
        if tag in ("sup", "sub") and self.field in ("td", "th"):
            self.script = tag

    def handle_data(self, text):
        if not self.skip and self.field:
            if self.script == "sup":
                text = text.translate(_EXPONENTS)
            elif self.script == "sub":
                text = "_{" + text + "}"
            self.buf.append(text)

    def handle_endtag(self, tag):
        if tag in ("style", "script", "nav", "aside", "footer", "noscript", "iframe"):
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("sup", "sub"):
            self.script = None
        if tag == self.field:
            s = " ".join("".join(self.buf).split())
            self.field = None
            if tag == "p" and s and self.table is None:
                self.src.paras.append((self.header, s))
            elif tag in ("h1", "title") and (tag == "h1" or not self.src.title):
                self.src.title = s
            elif tag in ("h2", "h3"):
                self.header = s[:250]
            elif tag in ("td", "th") and self.row is not None:
                self.row.append(s)
            elif tag == "caption" and self.table is not None:
                self.table["caption"] = s[:500]
        if tag == "thead":
            self.head = False
        if tag == "tr" and self.table is not None and self.row:
            self.table["headers" if self.head else "rows"].append(self.row)
            self.row = None
        if tag == "table" and self.table is not None:
            self.src.tables.append(self.table)
            self.table = None


def _latex(text):
    text = re.sub(r"(?<!\\)%[^\n]*", "", text)

    def arg(key):
        m = re.search(r"\\" + key + r"\s*\{([^{}]{1,600})\}", text)
        return m[1] if m else ""

    src = _Source("latex", arg("title"), _doi(arg("doi")))
    body = text.split(r"\begin{document}", 1)[-1].split(r"\end{document}", 1)[0]
    body = body.split(r"\begin{thebibliography}", 1)[0]
    # Parse as inert text; do not read files, evaluate macros or run a TeX binary.
    body = re.sub(
        r"\\(?:input|include|bibliography|includegraphics)\s*(?:\[[^\]]*\])?\s*\{[^{}]*\}", " ", body
    )
    head = ""
    for token in re.split(
        r"(\\(?:sub)*section\*?\s*\{[^{}]*\}|\\begin\{equation\*?\}.*?\\end\{equation\*?\}|\\\[.*?\\\])",
        body,
        flags=re.DOTALL,
    ):
        if re.match(r"\\(?:sub)*section", token):
            head = token.split("{", 1)[1].rstrip("}")[:250]
        elif token.startswith((r"\begin{equation", r"\[")):
            label = re.search(r"\\tag\{([^{}]+)\}", token)
            tex = re.sub(r"\\(?:begin|end)\{equation\*?\}|\\\[|\\\]", "", token)
            src.formulas.append(
                {"label": _num(label[1]) if label else "", "tex": _tex_formula(tex), "heading": head}
            )
        else:
            for para in re.split(r"\n\s*\n", token):
                raw = re.sub(r"\\(?:cite\w*|label|ref|eqref)\s*\{[^{}]*\}", " ", para)
                raw = " ".join(re.sub(r"\\[A-Za-z]+\*?", " ", raw).replace("{", "").replace("}", "").split())
                if raw:
                    src.paras.append((head, raw))
    return src


def read_companion(path):
    path = Path(path)
    if not path.is_file() or path.stat().st_size > _MAX_BYTES:
        raise ValueError("Companion must be a local document of at most 24 MiB")
    with path.open("rb") as f:
        data = f.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("Companion changed during reading")
    ext = path.suffix.casefold()
    if ext in (".xml", ".jats", ".nxml"):
        try:
            source = _xml(data)
        except (ET.ParseError, RecursionError) as exc:
            raise ValueError("Cannot read this JATS document") from exc
    elif ext in (".htm", ".html"):
        parser = _HTML()
        parser.feed(data.decode("utf-8-sig"))
        parser.close()
        source = parser.src
    elif ext in (".tex", ".latex"):
        source = _latex(data.decode("utf-8-sig"))
    else:
        raise ValueError("Expected a JATS XML, HTML or LaTeX companion")
    return source, sha256(data).hexdigest()


def _locations(doc, source):
    front = _REFERENCES.split(doc.pages[0].raw_text, maxsplit=1)[0]
    title = _compact(source.title)
    doi = source.doi.casefold()
    # Require an identifying title or DOI in the PDF front matter as well as
    # body evidence. A DOI in the bibliography alone cannot authorize attachment.
    pdf = _compact(front)
    cleaned = re.sub("[\u00ad\u200a-\u200f\ufeff]", "", front)
    cleaned = re.sub(r"(10\.\d{4,9}/)\s+", r"\1", cleaned)
    cleaned = re.sub(r"(10\.\d{4,9}/[\w.-]+\.)[ \t]*\r?\n(\d{4,})(?=\s|$)", r"\1\2", cleaned)
    identifiers = [_doi(m[0]) for m in _DOI.finditer(cleaned)]
    # Data links and bibliographic references are also DOIs. Require the
    # first article identifier. A broken prefix alone cannot establish it.
    if doi and (not identifiers or identifiers[0] != doi):
        raise ValueError("Companion DOI does not match the PDF front matter")
    if not doi and not (len(title) >= 12 and title in pdf):
        raise ValueError("Companion has neither a matching DOI nor a matching title")
    if doi and title and title not in pdf:
        raise ValueError("Companion title differs from the PDF")
    if doi and not title and set(identifiers) != {doi}:
        raise ValueError("Ambiguous DOI without a matching title")
    pages = [_compact(p.text) for p in doc.pages]
    index = {}
    all_pins = set()
    for i, (_, paragraph) in enumerate(source.paras):
        s = _compact(paragraph)
        pins = [s[j : j + 42] for j in range(0, len(s) - 41, 42)]
        if not pins and len(s) >= 24:
            pins = [s]
        for pin in pins:
            all_pins.add(pin)
        index[i] = pins
    if not all_pins:
        raise ValueError("No independent body anchors in companion")
    # Only unique page matches contribute to the evidence.
    locations = defaultdict(list)
    for n, text in enumerate(pages, 1):
        for pin in all_pins:
            if pin in text:
                locations[pin].append(n)
    hits = {s: v[0] for s, v in locations.items() if len(v) == 1}
    minimum = 2 if doi else 3
    if len(hits) < minimum or len(hits) / len(all_pins) < (0.62 if doi else 0.8):
        raise ValueError("Insufficient text agreement with this version of the PDF")
    positions = {}
    for i, pins in index.items():
        best = Counter(hits[x] for x in pins if x in hits)
        if best:
            page, n = best.most_common(1)[0]
            if n * 2 > len(pins):
                positions[i] = page
    return positions, len(hits), len(all_pins)


def _comparison_cell(value):
    # NFKC would conflate 10² with 102 and 10⁻⁴ with subtraction.
    text = re.sub(
        r"[⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁽⁾]+", lambda m: "^{" + unicodedata.normalize("NFKC", m[0]) + "}", value or ""
    )
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = unicodedata.normalize("NFC", text).replace("−", "-").replace("–", "-")
    return "".join(text.split())


def _row(row):
    return tuple(_comparison_cell(c) for c in row)


def _align_tables(doc, source, digest):
    anchors = [
        (p, i, tab, Counter(_row(r) for r in tab["rows"]))
        for p in doc.pages
        for i, tab in enumerate(p.tables)
        if tab["rows"]
    ]
    used = set()
    for ext in source.tables:
        rows = [r for r in ext["rows"] if len(r) >= 2]
        keys = Counter(_row(r) for r in rows if len("".join(_row(r))) >= 7)
        if not keys:
            continue
        scores = [(sum((native & keys).values()), i) for i, (_, _, _, native) in enumerate(anchors)]
        if not scores:
            continue
        score, idx = max(scores)
        if score < min(2, len(keys)) or sum(s == score for s, _ in scores) > 1 or idx in used:
            continue
        used.add(idx)
        p, i, tab, _native = anchors[idx]
        # Preserve the PDF values. Discrepancies are for inspection only.
        exact = [n for n, r in enumerate(tab["rows"]) if _row(r) in keys]
        by_name = defaultdict(list)
        for r in keys:
            by_name[r[0]].append(r)
        conflicts = [
            n
            for n, r in enumerate(tab["rows"])
            if r
            and _comparison_cell(r[0])
            and len(by_name.get(_comparison_cell(r[0]), [])) == 1
            and len(r) == len(by_name[_comparison_cell(r[0])][0])
            and _row(r) not in keys
        ]
        if conflicts:
            p.warnings.append("companion-table-difference")
        p.supplements.append(
            {
                "kind": "table",
                "table": i,
                "source": digest,
                "label": ext["label"],
                "caption": ext["caption"],
                "headers": ext["headers"],
                "matched_rows": exact,
                "check_rows": conflicts,
            }
        )


def _align_math(doc, source, digest):
    locations = defaultdict(list)
    counts = Counter(v["label"] for v in source.formulas if v["label"])
    for page in doc.pages:
        for i, formula in enumerate(page.formulas):
            if label := formula.get("label"):
                locations[label].append((page, i))
    for eq in source.formulas:
        ident = eq["label"]
        if not ident or counts[ident] != 1 or len(locations[ident]) != 1:
            continue
        page, index = locations[ident][0]
        candidate = page.formulas[index]
        ocr = candidate.get("tex", "")
        reasons = differences(ocr, eq)
        if reasons and "companion-symbol-difference" not in page.warnings:
            page.warnings.append("companion-symbol-difference")
        page.supplements.append(
            dict(kind="formula", formula=index, source=digest, verified=False, differences=reasons, **eq)
        )


def attach(doc, path):
    source, digest = read_companion(path)
    if any(item["sha256"] == digest for item in doc.references):
        return
    positions, hits, total = _locations(doc, source)
    for i, n in positions.items():
        heading, _ = source.paras[i]
        if heading and heading not in [v.get("heading") for v in doc.pages[n - 1].supplements]:
            doc.pages[n - 1].supplements.append(
                {"kind": "section", "heading": heading, "source": digest, "paragraph": i}
            )
    _align_tables(doc, source, digest)
    _align_math(doc, source, digest)
    doc.references.append(
        {
            "format": source.kind,
            "sha256": digest,
            "title": source.title[:600],
            "doi": source.doi,
            "matched_anchors": hits,
            "total_anchors": total,
            "matched_paragraphs": len(positions),
            "tables": len(source.tables),
            "formulas": len(source.formulas),
            "status": "aligned-candidate",
        }
    )
