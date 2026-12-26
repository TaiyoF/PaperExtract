"""Compare the installed reader against the recorded, hash-checked public corpus."""

import argparse
import importlib.util
import json
import re
from hashlib import sha256
from pathlib import Path
from statistics import mean

from paperextract import extract

# Pin the original evaluator. Study code, the manifest and downloaded papers stay outside this repository.
EVALUATOR = "95969875e66d4826dbee4e04842f695a33adac654767d53d812121f221912529"


def load_evaluator(folder):
    script = folder / "再測定.py"
    raw = script.read_bytes()
    if sha256(raw).hexdigest() != EVALUATOR:
        raise ValueError("Unexpected evaluation script revision")
    spec = importlib.util.spec_from_file_location("reference", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def read_sources(folder, item):
    key = item["key"]
    body = (folder / (key + ".txt")).read_bytes()
    index = json.loads((folder / (key + ".pages.json")).read_bytes())
    doc = index["paperextract"]
    if (
        index.get("source") != key + ".txt"
        or doc.get("schema") != 1
        or doc["sha256"] != item["pdf_sha256"]
        or doc["text_sha256"] != sha256(body).hexdigest()
        or sha256((folder / (key + ".pdf")).read_bytes()).hexdigest() != doc["sha256"]
    ):
        raise ValueError(f"Source mismatch: {key}")
    parts = body.decode("utf-8").split("\f")
    if len(parts) != item["pages"] + 1 or parts[-1]:
        raise ValueError(f"Page break mismatch: {key}")
    start = 1
    for i, (part, page, entry) in enumerate(zip(parts[:-1], doc["pages"], index["pages"], strict=True), 1):
        end = start + part.count("\n") - 1
        if entry != {"page": i, "start_line": start, "end_line": end} or (
            page["number"],
            page["start_line"],
            page["end_line"],
        ) != (i, start, end):
            raise ValueError(f"Page index mismatch: {key} page {i}")
        start = end + 1
    return [s.rstrip("\n") for s in parts[:-1]], doc["pages"]


def extended_corpus(folder, originals):
    """The extended manifest supplies data only. Use the original pinned evaluator."""
    manifest = json.loads((folder / "追加検証.json").read_bytes())
    papers = list(originals)
    if manifest.get("schema") != 1 or manifest.get("evaluator_sha256") != EVALUATOR:
        raise ValueError("Unknown benchmark format")
    for item in manifest["additional"]:
        if not re.fullmatch(r"PMC[1-9][0-9]*\.[1-9][0-9]*", item["key"]):
            raise ValueError("Invalid article key")
        for ext in ("pdf", "xml"):
            key = item["key"]
            if item[ext] != f"https://pmc-oa-opendata.s3.amazonaws.com/{key}/{key}.{ext}" or not re.fullmatch(
                "[0-9a-f]{64}", item[ext + "_sha256"]
            ):
                raise ValueError("Invalid article source")
        papers.append({**item, "group": "en"})
    cases = manifest["cases"]
    if (
        set(cases) != {p["key"] for p in papers}
        or len(cases) != len(papers)
        or len({p["doi"].casefold() for p in papers}) != len(papers)
    ):
        raise ValueError("Duplicate or missing benchmark case")
    return papers, cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--study", type=Path, required=True)
    parser.add_argument("--papers", type=Path, required=True)
    parser.add_argument("--fetch", action="store_true", help="Retrieve missing published PDFs and XML")
    parser.add_argument("--sources", type=Path, help="Check saved PDF, text and page-index files instead of re-extracting")
    parser.add_argument(
        "--extended",
        action="store_true",
        help="Include the separate benchmarking cohorts and check each paper for regressions",
    )
    parser.add_argument(
        "--companions",
        action="store_true",
        help="Require the paired JATS files to match without changing the PDF text",
    )
    args = parser.parse_args()
    ref = load_evaluator(args.study)
    papers = ref.RESULTS["papers"]
    cases = {}
    if args.extended:
        papers, cases = extended_corpus(args.study, papers)
    if args.sources and args.companions:
        parser.error("Use --companions only when extracting the original PDFs")
    order, scores, regressions = [], [], {}
    row_count = number_count = anchored = 0
    for item in papers:
        key = item["key"]
        path = ref.getfile(item, "pdf", args.papers, args.fetch)
        if args.sources:
            pages, metadata = read_sources(args.sources, item)
        else:
            result = extract(path, tables="auto", formulas="auto")
            metadata = result.as_dict()["pages"]
            pages = [p.text for p in result.pages]
        if len(pages) != item["pages"]:
            raise ValueError(f"Changed page count: {key}")
        if item["group"] == "ja":
            values = ref.japanese(pages, item["probes"])
            goal = item["scores"]["library"]
        else:
            xml = ref.getfile(item, "xml", args.papers, args.fetch)
            if args.companions:
                from paperextract.companions import attach

                original = result.text_sha256
                attach(result, xml)
                if result.text_sha256 != original or result.references[0]["sha256"] != item["xml_sha256"]:
                    raise ValueError(f"Companion changed evidence: {key}")
                anchored += 1
            values = ref.score(pages, xml)
            native_rows = {
                tuple(ref.cell(v) for v in row)
                for page in metadata
                for table in page["tables"]
                for row in table["rows"]
                if ref.eligible([ref.cell(v) for v in row])
            }
            _, numbers, expected = ref.reference(xml)
            row_count += len(expected)
            number_count += len(numbers)
            values["grid"] = sum(row in native_rows for row in expected)
            if not cases:
                goal = dict(item["scores"]["qfix"], grid=item["grid"]["replay"])
            else:
                missing = {i for i, row in enumerate(expected, 1) if row not in native_rows}
                lost = sorted(missing - set(cases[key]["missing_rows"]))
                if lost:
                    regressions[key] = {"lost_rows": lost}
            order.append(values["ordered"] / item["blocks"])
        if cases:
            goal = cases[key]["current"]
        changes = {k: v - goal[k] for k, v in values.items() if v < goal[k]}
        if changes:
            regressions.setdefault(key, {}).update(changes)
        errors = [w for p in metadata for w in p["warnings"] if ":" in w]
        if errors:
            regressions.setdefault(key, {})["warnings"] = errors
        scores.append((key, len(pages), values))
        print(key, values, flush=True)
    print(
        json.dumps(
            {
                "papers": len(scores),
                "pages": sum(n for _, n, _ in scores),
                "english_order_pct": round(mean(order) * 100, 4),
                "grid": sum(v.get("grid", 0) for _, _, v in scores),
                "grid_total": row_count,
                "numeric": sum(v.get("numeric", 0) for _, _, v in scores),
                "numeric_total": number_count,
                "aligned_articles": anchored,
                "japanese_continuous": sum(v.get("continuous", 0) for _, _, v in scores),
                "regressions": regressions,
            },
            ensure_ascii=False,
        )
    )
    return int(bool(regressions))


if __name__ == "__main__":
    raise SystemExit(main())
