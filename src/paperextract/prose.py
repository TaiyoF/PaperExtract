"""Reflow text for quotations without changing the reader API."""

import itertools
import re
from dataclasses import replace
from statistics import median

import pymupdf as pdf

from . import reading
from .tables import CAPTION

_CJK = re.compile(r"[ぁ-ゖァ-ヺー一-龯々]")
_STOP = re.compile(r"[。！？!?：:．.]([」』”’）)])?$")
_NEW = re.compile(r"^(?:[・•●◆■]|[【「『]|図表?\s*\d|表\s*\d|[①-⑳]|[（(][\dA-Za-z]+[）)])")


def _vertical(page, omitted, data):
    # In vertical Japanese a column runs top-to-bottom and columns run right-to-left.
    # A sideways caption or individual vertical label must not reorder a horizontal article.
    if page.rotation:
        return None
    vertical = []
    total = 0
    for b in data["blocks"]:
        if b["number"] in omitted:
            continue
        for line in b.get("lines", ()):
            text = "".join(s["text"] for s in line["spans"]).strip()
            if not text:
                continue
            total += len(text)
            if line.get("wmode") == 1 or line["dir"][1] > 0.97:
                x, y, x1, y1 = line["bbox"]
                vertical.append(((x + x1) / 2, y, y1, max(1, x1 - x), text))
    if len(vertical) < 2 or sum(len(item[-1]) for item in vertical) < total * 0.95:
        return None
    if not any(_CJK.search(t[-1]) for t in vertical):
        return None
    columns = []
    em = median(item[3] for item in vertical)
    for x, y, y1, width, text in sorted(vertical, key=lambda item: (-item[0], item[1])):
        if not columns or abs(columns[-1][0][0] - x) > 0.48 * em:
            columns.append([])
        columns[-1].append((x, y, y1, text))
    if len(columns) < 2:
        return None
    # Leave mixed layouts intact rather than dropping a short horizontal annotation.
    if sum(len(t[-1]) for t in vertical) != total:
        return None
    return "\n".join("".join(item[3] for item in sorted(col, key=lambda p: p[1])) for col in columns)


def _continue(prev, cur, peers):
    if prev.math or cur.math or prev.equation or cur.equation or prev.style != cur.style:
        return False
    em = max(prev.size, cur.size)
    if em < 1 or abs(prev.size - cur.size) > 0.15 * em or abs(prev.x - cur.x) > 0.6 * em:
        return False
    if not 0.7 * em < cur.y - prev.y < 2.15 * em or prev.right - prev.x < 12 * em:
        return False
    if (
        not (_CJK.search(prev.text[-1:]) and _CJK.match(cur.text))
        or _STOP.search(prev.text)
        or _NEW.match(cur.text)
    ):
        return False
    # Consecutive short independent headings must not be merged. The preceding
    # line has to fill a column whose edge repeats elsewhere on this page.
    return sum(abs(p.right - prev.right) < 0.8 * em and abs(p.x - prev.x) < 1.4 * em for p in peers) >= 3


def _note_markers(page, lines):
    """Broken ActualText can map several different raised note markers to U+0004."""
    if page.rotation or not any("\x04" in line.text or "\x07" in line.text for line in lines):
        return lines
    alternatives = page.get_text("dict", flags=reading.FLAGS | pdf.TEXT_IGNORE_ACTUALTEXT)
    spans = [t for b in alternatives["blocks"] for t in b.get("lines", [])]
    result = []
    for i, line in enumerate(lines):
        if "\x04" not in line.text and "\x07" not in line.text:
            result.append(line)
            continue
        matches = [
            "".join(s["text"] for s in row["spans"]).strip()
            for row in spans
            if abs(row["bbox"][0] - line.x) < 1
            and abs(row["bbox"][1] - line.y) < 1
            and abs(row["bbox"][2] - line.right) < 1
        ]
        if len(matches) != 1:
            result.append(line)
            continue
        value = " ".join(matches[0].split())
        if "\x07" in line.text and "".join(line.text.replace("\x07", "").split()) == "".join(value.split()):
            result.append(replace(line, text=value))
            continue
        after = lines[i + 1] if i + 1 < len(lines) else None
        if (
            not re.fullmatch(r"\x04(?:,\s*\d+)*", line.text)
            or not re.fullmatch(r"\d+(?:,\s*\d+)*", value)
            or not after
            or line.size > 0.8 * after.size
            or abs(after.y - line.y) > 0.35 * after.size
            or abs(after.x - line.right) > 0.6 * after.size
        ):
            result.append(line)
            continue
        # Keep the marker at the adjacent word, out of the main numerical data.
        marker = value.translate(reading.SUPERSCRIPT)
        if (
            result
            and abs(result[-1].right - line.x) < 0.5 * after.size
            and abs(result[-1].y - after.y) < 0.35 * after.size
        ):
            prev = result[-1]
            result[-1] = replace(prev, text=prev.text + marker, right=line.right)
        else:
            lines[i + 1] = replace(after, text=marker + " " + after.text, x=line.x)
    return result


def _leading_table(rows, width):
    """Keep full-width rows above two-column Japanese prose together."""
    if not rows or not CAPTION.match(min(rows, key=lambda x: x.y).text):
        return "", rows
    bands = []
    for line in sorted(rows, key=lambda v: (v.y + v.bottom) / 2):
        if not bands or abs(line.y + line.bottom - bands[-1][0].y - bands[-1][0].bottom) > line.size:
            bands.append([])
        bands[-1].append(line)
    data = []
    for i, band in enumerate(bands):
        band.sort(key=lambda x: x.x)
        if (
            len(band) >= 5
            and band[-1].right - band[0].x > 0.55 * width
            and sum(bool(re.fullmatch(r"[−+\-]?\d+(?:\.\d+)?%?", x.text)) for x in band) >= 3
        ):
            data.append(i)
    if len(data) < 3 or data[0] > 7 or any(b - a > 3 for a, b in itertools.pairwise(data)):
        return "", rows
    stop = data[-1] + 1
    if any(len(x.text) > 60 for band in bands[:stop] for x in band):
        return "", rows
    selected = {id(x) for band in bands[:stop] for x in band}
    table = "\n".join("\t".join(x.text for x in band) for band in bands[:stop])
    return table, [x for x in rows if id(x) not in selected]


def reflow(page, omitted):
    data = page.get_text("dict", flags=reading.FLAGS)
    vertical = _vertical(page, omitted, data)
    if vertical:
        return vertical, "vertical"
    groups = []
    toc = {}
    lines = list(reading.lines(page, set(), margin_blocks=omitted, data=data))
    del data
    lines = _note_markers(page, lines)
    table, lines = _leading_table(lines, page.rect.width) if not page.rotation else ("", lines)
    value = reading.paragraphs_from_lines(page, lines, groups, toc, margin_blocks=omitted)
    if table:
        table += "\n\n" if value else ""
    # A raised ² may be sorted just after the opening parenthesis. Restore
    # the source sequence only when the native PDF independently shows it.
    if re.search(r"χ[（(]²\d", value):
        native = "".join(page.get_text().split())

        def statistic(m):
            original = "χ²" + m[1] + m[2]
            return original if original in native else m[0]

        value = re.sub(r"χ([（(])²(\d+[）)])", statistic, value)
    parts = value.split("\n\n")
    if not groups or len(groups) != len(parts) or toc:
        return table + value, "reading"
    peers = [line for g in groups for line in g if _CJK.search(line.text)]
    result = [parts[0]]
    for i, part in enumerate(parts[1:], 1):
        a, b = groups[i - 1], groups[i]
        if a and b and _continue(a[-1], b[0], peers):
            result[-1] += part
        else:
            result.append(part)
    return table + "\n\n".join(result), "reading"
