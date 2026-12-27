"""Extract immutable input snapshots. Geometry uses unrotated, top-left PDF points."""

import re
from collections import Counter
from contextlib import ExitStack, nullcontext
from hashlib import sha256
from importlib.metadata import PackageNotFoundError, version
from math import isfinite
from pathlib import Path
from typing import NamedTuple

import pymupdf as pdf

from . import __version__
from ._layout import PageLayout
from .document import Document, Page
from .formulas import SIGNAL, Recognizer, formula_regions
from .glyphs import corrected_bytes
from .prose import reflow
from .scans import fill_scans
from .tables import _EXPONENTS, CAPTION, repeated_columns, select_tables

_KANA = re.compile(r"[\u3041-\u3096\u30a1-\u30fa]")
_MATH_LINE = re.compile(r"(?m)^[^\n]{0,90}[=＝][^\n]{0,90}[（(]\d{1,3}[)）]\s*$")
_STACKED = re.compile(r"η²\s*p(?=\s*[=<>≤≥])")


def _installed(dist):
    try:
        return version(dist)
    except PackageNotFoundError:
        return None


def engine_id():
    return {
        "paperextract": __version__,
        "pymupdf": pdf.__version__,
        "fonttools": _installed("fonttools"),
        "pymupdf4llm": _installed("pymupdf4llm"),
        "layout": _installed("pymupdf-layout"),
        "table_text": "unicode-superscripts",
    }


_CONTENT = re.compile(
    r"[%=<>≤≥±]|(?:^|\s)(?:fig(?:ure)?|table|tab|appendix|sample|group|chapter|section|表|図)\.?\s*\d",
    re.IGNORECASE,
)
_FOLIO = re.compile(r"(?<!\S)\d{1,6}(?=\s|/|$)")


def _margin_keys(block, height, page_number):
    """Vary only one plausible folio. Its offset must track physical pagination."""
    _, y, _, bottom = block["bbox"]
    side = 1 if bottom < 0.115 * height else -1 if y > 0.885 * height else 0
    if not side:
        return
    text = " ".join(block["text"].split()).casefold()
    if len(text) >= 210 or _CONTENT.search(text):
        return
    yield side, text, None
    for match in _FOLIO.finditer(text):
        start, end = match.span()
        offset = int(match[0]) - page_number - 1
        if not offset or start == 0 or end == len(text):
            yield side, text[:start] + "#" + text[end:], offset


def _plain(text):
    return text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n").replace("\f", " ")


def _powers(text, block):
    """Restore raised powers of ten and the squares of common statistical symbols."""
    if "10" not in text and not re.search(r"[χηRr]", text):
        return text
    raw = []
    out = []
    for line in block.get("lines", ()):
        prefix = ""
        for span in line["spans"]:
            part = span["text"]
            raw.append(part)
            if (
                span["flags"] & pdf.TEXT_FONT_SUPERSCRIPT
                and (
                    re.search(r"(?<!\d)10$", prefix)
                    or (part == "2" and re.search(r"(?<![a-zA-Z])[χηRr]$", prefix))
                )
                and re.fullmatch(r"[+\-−]?\d{1,4}", part)
            ):
                part = part.translate(_EXPONENTS)
            prefix += part
        raw.append("\n")
        out.append(prefix + "\n")
    return "".join(out) if "".join(raw) == text else text


def _stacked_count(details):
    spans = [
        s
        for block in details.values()
        for line in block.get("lines", ())
        for s in line["spans"]
        if s["text"].strip()
    ]
    found = 0
    for a, b, c in zip(spans, spans[1:], spans[2:]):
        if (
            a["text"].endswith("η")
            and b["text"] == "2"
            and c["text"].strip() == "p"
            and b["origin"][1] < a["origin"][1] < c["origin"][1]
            and abs(b["origin"][0] - c["origin"][0]) < 0.3 * a["size"]
            and max(b["size"], c["size"]) < 0.9 * a["size"]
        ):
            found += 1
    return found


def _stats_order(text, details=None, *, stacked=None):
    """Read a stacked partial eta-squared as ηₚ², never as the p-value."""
    if "η²" not in text or (stacked is None and details is None):
        return text
    found = _stacked_count(details) if stacked is None else stacked
    if found and len(_STACKED.findall(text)) == found:
        return _STACKED.sub("ηₚ²", text)
    return text


class _NativePage(NamedTuple):
    """One page's evidence, with each block beside the text it adds to the body.

    The body text can restore a superscript that the block's own text lacks.
    Pairs keep the two together without a second lookup by list position.
    """

    page: Page
    body: list[tuple[dict, str]]
    stacked: int


def _native_page(page, original):
    # Share one MuPDF parse only within this page and extraction mode. A
    # corrected copy must never supply the original text used as evidence.
    crop = page.cropbox
    textpage = page.get_textpage(flags=pdf.TEXTFLAGS_BLOCKS)
    raw = page.get_text("blocks", textpage=textpage, sort=False)
    same_text = page is original and pdf.TEXTFLAGS_TEXT == pdf.TEXTFLAGS_BLOCKS
    source = original.get_text("text", sort=False, textpage=textpage if same_text else None)
    details = {block["number"]: block for block in page.get_text("dict", textpage=textpage)["blocks"]}
    del textpage
    body = []
    for b in raw:
        if b[6] != 0:
            continue
        detail = details.get(b[5], {})
        directions = dict.fromkeys(tuple(line["dir"]) for line in detail.get("lines", []))
        block = {
            "number": b[5],
            "bbox": list(b[:4]),
            "text": b[4],
            "directions": [list(v) for v in directions],
            "margin": False,
        }
        restored = _powers(b[4], detail)
        # Share the source string unless it changed. A long document would
        # otherwise hold most of its text twice until the second pass.
        body.append((block, restored if restored != b[4] else b[4]))
    stacked = _stacked_count(details) if any("η" in block["text"] for block, _ in body) else 0
    result = Page(
        page.number + 1,
        page.get_label(),
        crop.width,
        crop.height,
        page.rotation,
        "native",
        source,
        "",
        [block for block, _ in body],
    )
    return _NativePage(result, body, stacked)


def _extract_pages(doc, original, profile, *, trace=False):
    """Count recurring margins while parsing the native text once per page.

    Only the output blocks and their body text survive the first pass.
    Keep MuPDF pages, span dictionaries and text pages out of document-wide state.
    """
    markers = Counter()
    kana = chars = 0
    pending = []
    for page in doc:
        native = _native_page(page, page if doc is original else original[page.number])
        item = native.page
        pending.append(native)
        markers.update({key for b in item.blocks for key in _margin_keys(b, item.height, page.number)})
        if profile == "auto":
            for b in item.blocks:
                chars += len(b["text"])
                kana += len(_KANA.findall(b["text"]))
    use_reader = profile == "reading" or (profile == "auto" and kana >= 3 and kana * 50 >= chars)
    if trace:
        from .trace import PageTrace

    pages = []
    for item, body, stacked in pending:
        kept = []
        for block, text in body:
            block["margin"] = any(
                markers[key] >= 3 for key in _margin_keys(block, item.height, item.number - 1)
            )
            if not block["margin"]:
                kept.append(text)
        audit = PageTrace() if trace else None
        text = _stats_order("".join(kept), stacked=stacked)
        reader = use_reader and (profile == "reading" or _KANA.search(item.raw_text))
        _finish_page(doc, item, text, reader, audit)
        if audit is not None:
            source = original[item.number - 1] if doc is not original else None
            audit.finish(item, body, source, text, _STACKED)
        pages.append(item)
    return pages


def _finish_page(doc, item, text, reflow_text, trace=None):
    warnings, source = item.warnings, item.raw_text
    if not text.strip() and source.strip():
        # Leave the body empty but retain the page and its raw blocks in the evidence.
        warnings.append("only-margins")
    if reflow_text:
        try:
            omitted = {b["number"] for b in item.blocks if b["margin"]}
            value, kind = reflow(doc[item.number - 1], omitted, trace=trace)
            if value.strip():
                text = re.sub(r"\n{3,}", "\n\n", _plain(value)).strip()
                item.method = kind
            elif text.strip():
                warnings.append("empty-reader-result")
        except (
            RuntimeError,
            ValueError,
            IndexError,
            KeyError,
            TypeError,
            AttributeError,
            ArithmeticError,
        ) as exc:
            warnings.append(f"reading: {type(exc).__name__}")
    text = _plain(text).rstrip("\n")
    if not text.strip():
        warnings.append("no-text")
    if "\ufffd" in text or re.search(r"[\x01-\x08\x0b\x0e-\x1f\ue000-\uf8ff]|ð\d+Þ", text):
        warnings.append("check-glyphs")
    item.text = text


def _image_regions(doc, pages):
    """Record placed images in original coordinates, before layout bakes in rotation."""
    for item in pages:
        item.figures = []
        try:
            bounds = pdf.Rect(0, 0, item.width, item.height)
            for image in doc[item.number - 1].get_image_info():
                box = image["bbox"]
                if all(map(isfinite, box)) and bounds.intersects(pdf.Rect(box)):
                    item.figures.append({"bbox": list(box), "source": "pdf-image", "verified": False})
        except (RuntimeError, ValueError, TypeError, KeyError, ArithmeticError) as exc:
            item.warnings.append(f"figures: {type(exc).__name__}")


def _layout(doc, pages, table_mode, formula_mode, recognizer):
    table_set, equation_set = set(), set()
    for i, pg in enumerate(pages):
        if table_mode == "all" or (
            table_mode == "auto" and (CAPTION.search(pg.raw_text) or repeated_columns(pg.blocks))
        ):
            table_set.add(i)
        if formula_mode == "all" or (
            formula_mode == "auto" and (SIGNAL.search(pg.raw_text) or _MATH_LINE.search(pg.raw_text))
        ):
            equation_set.add(i)
    targets = sorted(table_set | equation_set)
    if not targets:
        return
    try:
        import pymupdf4llm as llm
    except ImportError as exc:
        llm = None
        missing = type(exc).__name__
    # One failing page must not discard the text layer or the other pages.
    for i in targets:
        pg = pages[i]
        try:
            # Layout operates in display orientation. Bake rotation into the
            # disposable in-memory copy, and return regions in get_text() space.
            page = doc[i]
            inverse = page.derotation_matrix
            if page.rotation:
                page.remove_rotation()
            chunk = {}
            layout = PageLayout(doc, i) if i in table_set else None
            if llm is None:
                pg.warnings.append(f"layout-unavailable: {missing}")
            else:
                try:
                    with layout.observe() if layout else nullcontext():
                        (candidate,) = llm.to_markdown(
                            doc, pages=[i], page_chunks=True, show_progress=False, use_ocr=False
                        )
                    metadata = candidate["metadata"]
                    if metadata.get("page_number", metadata.get("page")) != i + 1:
                        raise ValueError("unexpected layout page number")
                    chunk = candidate
                except Exception as exc:  # noqa: BLE001 - still try local borders and coordinates
                    pg.warnings.append(f"layout: {type(exc).__name__}")
            page = doc[i]
            tables = []
            if layout:
                with layout.for_tables(page) if chunk else nullcontext():
                    tables = select_tables(page, chunk, pg.warnings)
            formulas = formula_regions(page, chunk, recognizer, pg.warnings) if i in equation_set else []
            if pg.rotation:
                for region in tables + formulas:
                    region["bbox"] = list(pdf.Rect(region["bbox"]) * inverse)
                    if "cell_boxes" in region:
                        region["cell_boxes"] = [
                            [list(pdf.Rect(cell) * inverse) if cell else None for cell in row]
                            for row in region["cell_boxes"]
                        ]
            pg.tables, pg.formulas = tables, formulas
        except Exception as exc:  # noqa: BLE001 - Layout backends expose native and Python failures
            pg.warnings.append(f"layout: {type(exc).__name__}")


def _supplement(result, companions):
    if companions:
        from .companions import attach

        for source in [companions] if isinstance(companions, (str, Path)) else companions:
            attach(result, source)
    return result


def extract(
    source: Path | str | bytes,
    *,
    profile: str = "auto",
    tables: str = "off",
    formulas: str = "off",
    correct_symbols: bool = True,
    recognizer: Recognizer | None = None,
    cache_dir: Path | str | None = None,
    model_id: str | None = None,
    scan_ocr: str = "off",
    scan_recognizer: Recognizer | None = None,
    companions: tuple[Path | str, ...] = (),
    trace: bool = False,
    figures: bool = False,
) -> Document:
    """Read a local PDF. Opt into table/formula detection or a local OCR callback.

    Do not share a PyMuPDF document across threads. For parallel work use separate
    processes. Both recognition callbacks receive PNG bytes and return text.
    With trace=True, each text block records its original text and source/output
    spans. Offsets count Unicode code points within the block and page respectively.
    figures=True records embedded image locations as unverified figure candidates.
    """
    if profile not in ("auto", "reading", "native"):
        raise ValueError("profile must be auto, reading or native")
    if scan_ocr not in ("off", "auto", "ja", "en"):
        raise ValueError("scan_ocr must be off, auto, ja or en")
    if scan_recognizer is not None:
        if scan_ocr != "off":
            raise ValueError("Choose either scan_recognizer or scan_ocr")
        if cache_dir is not None and not model_id:
            raise ValueError("provide model_id when caching scan recognition")
    if tables not in ("off", "auto", "all") or formulas not in ("off", "auto", "all"):
        raise ValueError("tables and formulas must be off, auto or all")
    if recognizer is not None and formulas == "off":
        raise ValueError("a recognizer requires formula detection")
    if recognizer is not None and cache_dir is not None and not model_id:
        raise ValueError("provide model_id when caching formula recognition")
    data = source if isinstance(source, bytes) else Path(source).read_bytes()
    if not data:
        raise ValueError("empty PDF")
    digest = sha256(data).hexdigest()
    options = {
        "profile": profile,
        "tables": tables,
        "formulas": formulas,
        "correct_symbols": correct_symbols,
        "ocr": recognizer is not None,
        "model_id": model_id,
        "scan_ocr": "custom" if scan_recognizer is not None else scan_ocr,
    }
    if trace:
        options["trace"] = True
    if figures:
        options["figures"] = True
    engine = engine_id()
    if scan_ocr != "off":
        engine["scan_ocr"] = _installed("winrt-Windows.Media.Ocr")
    cache = None
    if cache_dir is not None:
        from .cache import Cache

        cache = Cache(cache_dir, digest, engine, options)
        if not isinstance(source, bytes) and cache.conflicts_with(Path(source)):
            cache = None
        elif (prior := cache.load()) is not None:
            return _supplement(prior, companions)
    with ExitStack() as stack:
        original = stack.enter_context(pdf.open(stream=data, filetype="pdf"))
        if original.needs_pass or not original.page_count:
            raise ValueError("encrypted or empty PDF")
        doc = original
        changes, warnings = [], []
        if correct_symbols:
            # Keep the source text and the original file independent of the corrected view.
            with pdf.open(stream=data, filetype="pdf") as scratch:
                corrected, changes, warnings = corrected_bytes(scratch)
            if corrected:
                doc = stack.enter_context(pdf.open(stream=corrected, filetype="pdf"))
        pages = _extract_pages(doc, original, profile, trace=trace)
        if figures:
            _image_regions(original, pages)
        fill_scans(doc, pages, scan_ocr, scan_recognizer)
        _layout(doc, pages, tables, formulas, recognizer)
    result = Document(digest, engine, options, pages, changes, warnings)
    if cache is not None:
        cache.save(result)
    # Cache only the PDF layer. No companion can contaminate another caller's view.
    return _supplement(result, companions)
