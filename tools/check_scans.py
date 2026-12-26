"""Check opt-in OCR on rasterized journal pages using saved native-layer anchors."""

import argparse
import bisect
import importlib.util
import json
from collections import defaultdict
from hashlib import sha256
from pathlib import Path

import pymupdf as pdf

from paperextract import extract


def count_ordered(normalized, expected, width):
    """Same non-overlapping order criterion as the published-text evaluator.

    Only hashes of reference fragments are stored, so scan each possible
    starting point in the new text rather than searching for the originals.
    """
    positions = defaultdict(list)
    for start in range(len(normalized) - width + 1):
        fragment = normalized[start : start + width]
        positions[sha256(fragment.encode()).hexdigest()].append(start)
    ends = []
    for fingerprint in expected:
        for start in reversed(positions.get(fingerprint, ())):
            n = bisect.bisect_right(ends, start)
            if n == len(ends):
                ends.append(start + width)
            else:
                ends[n] = min(ends[n], start + width)
    return len(ends)


def rasterized_page(path, number):
    """Keep both PDFs in memory. No re-encoding by an image converter."""
    with pdf.open(path) as original, pdf.open() as copy:
        if not 1 <= number <= len(original):
            raise ValueError("Unexpected page number")
        page = original[number - 1]
        image = page.get_pixmap(matrix=pdf.Matrix(2.5, 2.5), alpha=False)
        dst = copy.new_page(width=page.rect.width, height=page.rect.height)
        dst.insert_image(dst.rect, pixmap=image)
        return copy.tobytes()


def main():
    # Isolated Python omits even the script directory from sys.path.
    spec = importlib.util.spec_from_file_location("check_corpus", Path(__file__).with_name("check_corpus.py"))
    corpus = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(corpus)

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--papers", type=Path, required=True)
    parser.add_argument("--fetch", action="store_true")
    args = parser.parse_args()
    ref = corpus.load_evaluator(args.study)
    records, _ = corpus.extended_corpus(args.study, ref.RESULTS["papers"])
    by_id = {p["key"]: p for p in records}
    samples = json.loads((args.study / "追加検証.json").read_bytes())["scan_validation"]
    total = matched = baseline = 0
    lost = []
    for sample in samples:
        key = sample["key"]
        number = sample["page"]
        path = ref.getfile(by_id[key], "pdf", args.papers, args.fetch)
        image = rasterized_page(path, number)
        page = extract(image, scan_ocr="auto").pages[0]
        if not page.scan or page.scan["verified"] or page.raw_text or page.method != "scan-ocr":
            raise RuntimeError(f"{key} p{number}: Windows OCR unavailable or not marked as an estimate")
        text = ref.norm(" ".join(line["text"] for line in page.scan["lines"]))
        anchors = sample["sha256_20"]
        score = count_ordered(text, anchors, 20)
        if score < sample["current"]["ordered"]:
            lost.append([key, number])
        total += len(anchors)
        matched += score
        baseline += sample["engine_order"]["ordered"]
        print(key, number, page.scan["language"], score, len(anchors), flush=True)
    print(
        json.dumps(
            {
                "pages": len(samples),
                "ordered": matched,
                "segments": total,
                "engine_order": baseline,
                "below_recorded": lost,
            }
        )
    )
    return int(bool(lost))


if __name__ == "__main__":
    raise SystemExit(main())
