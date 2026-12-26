"""Optional page recognition via a caller-supplied function or Windows OCR."""

import asyncio
import re
from concurrent.futures import ThreadPoolExecutor
from statistics import median

import pymupdf as pdf


def _has_scan(page):
    size = page.rect.get_area()
    # Avoid reading an empty drawing or a decorative journal logo as a scan.
    return size > 0 and any(
        pdf.Rect(image["bbox"]).get_area() >= 0.6 * size for image in page.get_image_info()
    )


async def _recognize(pixels, width, height, tags):
    from winrt.windows.globalization import Language
    from winrt.windows.graphics.imaging import BitmapPixelFormat, SoftwareBitmap
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage.streams import DataWriter

    writer = DataWriter()
    try:
        writer.write_bytes(pixels)
        bitmap = SoftwareBitmap.create_copy_from_buffer(
            writer.detach_buffer(), BitmapPixelFormat.GRAY8, width, height
        )
        try:
            fallback = None
            for tag in tags:
                ocr = OcrEngine.try_create_from_language(Language(tag))
                if ocr is None:
                    continue
                result = await ocr.recognize_async(bitmap)
                lines = []
                for line in result.lines:
                    words = [w.bounding_rect for w in line.words]
                    text = re.sub(r"(?<=[ぁ-ヿ一-鿿]) +(?=[ぁ-ヿ一-鿿])", "", line.text).strip()
                    if not text or not words:
                        continue
                    box = [
                        min(w.x for w in words),
                        min(w.y for w in words),
                        max(w.x + w.width for w in words),
                        max(w.y + w.height for w in words),
                    ]
                    lines.append({"bbox": box, "text": text})
                if not lines:
                    continue
                if len(tags) == 1:
                    return tag, lines
                # The Japanese engine also returns Latin words. A non-empty
                # answer does not establish the language of a scanned page.
                text = "".join(line["text"] for line in lines)
                latin = len(re.findall("[A-Za-z]", text))
                jp = len(re.findall("[ぁ-ヿ一-鿿]", text))
                if tag == "ja":
                    if jp >= max(2, latin * 0.15):
                        return tag, lines
                    fallback = (tag, lines, latin)
                elif not fallback or latin >= 0.8 * fallback[2]:
                    return tag, lines
            if fallback:
                return fallback[:2]
        finally:
            bitmap.close()
    finally:
        writer.close()
    return "", []


def _order_table_lines(lines):
    """Keep multi-column prose intact. Reorder only repeated numeric grids."""
    if len(lines) < 9:
        return lines
    boxes = [r["bbox"] for r in lines]
    em = median(b[3] - b[1] for b in boxes)
    if em <= 0:
        return lines
    center = [(b[1] + b[3]) / 2 for b in boxes]
    bands = []
    for i in sorted(range(len(lines)), key=lambda i: center[i]):
        if not bands or center[i] - center[bands[-1][0]] > 0.6 * em:
            bands.append([])
        bands[-1].append(i)
    for band in bands:
        band.sort(key=lambda i: boxes[i][0])

    def numeric(i):
        v = lines[i]["text"]
        return (
            sum(c.isdigit() for c in v) >= 1
            and len(v) <= 32
            and len(re.findall(r"[a-zA-Zぁ-ヿ一-鿿]", v)) <= 3
        )

    def related(a, b):
        # Match distinct cell starts. Do not sort two paragraphs by baseline.
        return sum(any(abs(boxes[i][0] - boxes[j][0]) < em for j in b) for i in a) >= 3

    sections = []
    for j, band in enumerate(bands):
        if len(band) < 3 or sum(numeric(i) for i in band) < 2:
            continue
        if (
            not sections
            or center[band[0]] - center[bands[sections[-1][-1]][0]] > 4 * em
            or not related(band, bands[sections[-1][0]])
        ):
            sections.append([])
        sections[-1].append(j)
    merged = []
    for group in sections:
        if (
            merged
            and center[bands[group[0]][0]] - center[bands[merged[-1][-1]][0]] <= 4 * em
            and related(bands[group[0]], bands[merged[-1][-1]])
        ):
            merged[-1].extend(group)
        else:
            merged.append(group[:])
    sections = merged
    full = max(b[2] for b in boxes) - min(b[0] for b in boxes)
    result = list(range(len(lines)))
    prev_end = -1
    for section in sections:
        if len(section) < 3:
            continue
        first, last = section[0], section[-1]
        anchors = bands[first]
        for j in reversed(range(max(prev_end + 1, first - 3), first)):
            if center[anchors[0]] - center[bands[j][0]] > 5 * em:
                break
            if related(bands[j], anchors):
                first = j
                break
        prev_end = last
        order = [i for band in bands[first : last + 1] for i in band]
        width = max(boxes[i][2] for i in order) - min(boxes[i][0] for i in order)
        dense = (
            width >= 0.58 * full
            and sum(len(bands[j]) >= 5 and sum(numeric(i) for i in bands[j]) >= 3 for j in section) >= 4
        )
        narrow = (
            len(section) >= 6
            and sum(len(bands[j]) == 4 and sum(numeric(i) for i in bands[j]) >= 3 for j in section)
            >= 0.75 * len(section)
            and all(boxes[i][2] - boxes[i][0] < 0.35 * width for i in order)
        )
        if (not narrow and not dense) or any(
            boxes[i][2] - boxes[i][0] > 0.33 * full or len(lines[i]["text"]) > 38 for i in order
        ):
            continue
        # Place the recovered rows together only when other text
        # already consists of an uninterrupted prefix and suffix.
        members = set(order)
        before = [i for i in result if i not in members and center[i] < center[anchors[0]]]
        after = [i for i in result if i not in members and center[i] >= center[anchors[0]]]
        if before + after == [i for i in result if i not in members]:
            result = before + order + after
    return [lines[i] for i in result]


def _legibility(lines):
    # An orientation hint, not a confidence probability. A few punctuation
    # marks, digits, or isolated Latin letters are poor evidence of orientation.
    return sum(
        len(s)
        for line in lines
        for s in re.findall(r"[a-zA-Z]{3,}|[ぁ-んァ-ヶ一-鿿]{3,}|[0-9][.,][0-9]{2,}", line["text"])
    )


def _read_rotation(page, tags, pool, turn):
    scale = min(3, 2700 / max(page.rect.width, page.rect.height))
    transform = pdf.Matrix(scale, scale).prerotate(turn)
    pix = page.get_pixmap(matrix=transform, colorspace=pdf.csGRAY, alpha=False)
    # Keep the document and pixmap on this thread. WinRT owns its own loop.
    operation = _recognize(pix.samples, pix.width, pix.height, tags)
    tag, lines = pool.submit(asyncio.run, operation).result()
    return _legibility(lines), turn, tag, lines, (pix.x, pix.y), transform


def _scan_page(page, tags, pool):
    best = _read_rotation(page, tags, pool, 0)
    # WinRT can detect vertical Japanese even on rotated English pages.
    # Strong Latin text in several tall line boxes is independent evidence
    # for checking a quarter turn, even if it produced plenty of words.
    tall = [v["text"] for v in best[3] if pdf.Rect(v["bbox"]).height > 2 * pdf.Rect(v["bbox"]).width]
    vertical_latin = (
        len(tall) >= 3
        and len(tall) * 2 > len(best[3])
        and len(re.findall("[A-Za-z]", "".join(tall))) > 0.6 * len("".join(tall))
    )
    if best[0] < 240 or vertical_latin:
        base = best[0]
        for turn in (90, 270, 180):
            other = _read_rotation(page, tags, pool, turn)
            threshold = (
                max(base * 1.05, base + 12)
                if vertical_latin and turn != 180 and other[2] == "en-US"
                else max(base * 1.55, base + 60)
            )
            if other[0] > max(best[0], threshold):
                best = other
    _, turn, tag, lines, origin, transform = best
    lines = _order_table_lines(lines)
    for line in lines:
        rect = pdf.Rect(line["bbox"]) + (*origin, *origin)
        line["bbox"] = list(rect * ~transform * page.derotation_matrix)
    return tag, lines, turn


def _custom_scan(page, recognize):
    scale = min(3, 2700 / max(page.rect.width, page.rect.height))
    image = page.get_pixmap(matrix=pdf.Matrix(scale, scale), alpha=False)
    value = recognize(image.tobytes("png"))
    if not value:
        return []
    if not isinstance(value, str) or "\f" in value or "\x00" in value:
        raise ValueError("Expected one page of OCR text")
    # A plain-text adapter cannot provide reliable coordinates.
    return [{"text": line, "bbox": None} for line in value.strip().splitlines()]


def fill_scans(doc, pages, language, recognizer=None):
    if language == "off" and recognizer is None:
        return
    if language == "auto":
        tags = ["ja", "en-US"]
    else:
        tags = ["en-US" if language == "en" else "ja"]
    with ThreadPoolExecutor(max_workers=1) as pool:
        for pg in pages:
            if pg.text.strip():
                continue
            page = doc[pg.number - 1]
            try:
                if not _has_scan(page):
                    continue
                if recognizer is not None:
                    try:
                        lines = _custom_scan(page, recognizer)
                    except Exception as exc:  # noqa: BLE001 - isolate user code per page
                        pg.warnings.append(f"scan-ocr: {type(exc).__name__}")
                        continue
                    tag, turn = None, 0
                else:
                    tag, lines, turn = _scan_page(page, tags, pool)
            except (ImportError, OSError, ValueError, RuntimeError, AttributeError) as exc:
                pg.warnings.append(f"scan-ocr: {type(exc).__name__}")
                continue
            if not lines:
                pg.warnings.append("scan-ocr-unavailable")
                continue
            pg.scan = {"language": tag, "verified": False, "lines": lines, "rotation_applied": turn}
            pg.text = "〔OCR・原本未照合〕\n" + "\n".join(l["text"] for l in lines)
            pg.method = "scan-ocr"
            pg.warnings = [w for w in pg.warnings if w != "no-text"] + ["scan-ocr-unverified"]
