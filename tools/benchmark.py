"""Time synthetic documents. Optionally compare every output against another source checkout."""

import argparse
import importlib.util
import json
import statistics
import sys
import time
from contextlib import redirect_stdout
from dataclasses import asdict
from pathlib import Path

import pymupdf as pdf

import paperextract
from paperextract import _spatial, grid


def reference(path):
    package = path.resolve() / "src/paperextract"
    spec = importlib.util.spec_from_file_location(
        "_paperextract_reference", package / "__init__.py", submodule_search_locations=[str(package)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def document(kind, pages):
    with pdf.open() as doc:
        for n in range(pages):
            page = doc.new_page(width=600, height=842)
            shape = page.new_shape()
            shape.insert_text((50, 34), f"Sample Journal    {n + 1}", fontsize=9)
            if kind == "table":
                shape.insert_text((40, 75), f"Table {n + 1}. Estimates by condition", fontsize=10)
                for r in range(40):
                    for c in range(9):
                        x, y = 43 + c * 56, 100 + r * 15
                        value = (
                            ("Task" if c == 0 else f"M{c}")
                            if not r
                            else (f"Item {r}" if c == 0 else f"{(c + 3) / (r + 1):.3f}")
                        )
                        shape.insert_text((x, y), value, fontsize=8)
                        if r and c and (c + r) % 3 == 0:
                            x += pdf.get_text_length(value, fontsize=8)
                            shape.insert_text((x, y - 3), "2", fontsize=5)
                for r in range(41):
                    shape.draw_line((40, 89 + r * 15), (544, 89 + r * 15))
                for c in range(10):
                    shape.draw_line((40 + c * 56, 89), (40 + c * 56, 689))
                shape.finish(width=0.4)
            else:
                for col in range(2):
                    for r in range(50):
                        x, y = 40 + col * 270, 70 + 14 * r
                        if kind == "japanese":
                            shape.insert_text(
                                (x, y),
                                f"{r + 1}　読み取った文章の順序を確かめるための例です。",
                                fontname="japan",
                                fontsize=8,
                            )
                        elif kind == "math" and r % 3 == 0:
                            for k, char in enumerate("a+b=c/x+y-z"):
                                shape.insert_text((x + 15 * k, y), char, fontname="symb", fontsize=10)
                        else:
                            shape.insert_text(
                                (x, y), f"Row {r + 1}: sample text for a two-column document.", fontsize=9
                            )
            shape.commit()
        return doc.tobytes(garbage=4, deflate=True)


def read_text(module, data):
    # Convert groups after timing: the caller receives lines, not serialized dictionaries.
    with pdf.open(stream=data, filetype="pdf") as doc:
        heads = module.reading.running_heads(doc)
        result = []
        for page in doc:
            groups, toc = [], {}
            text = module.reading.paragraphs(page, heads, groups, toc)
            result.append((text, groups, toc))
        return result


def snapshot(value):
    if isinstance(value, list):
        return [(text, [[asdict(line) for line in g] for g in groups], toc) for text, groups, toc in value]
    if hasattr(value, "pages"):
        return asdict(value)
    return value


def compare(name, operations, repeat):
    # Warm both paths before measuring. Check each run outside the timing window.
    expected = snapshot(next(iter(operations.values()))())
    if not expected:
        raise ValueError(f"{name}: empty result")
    for key, operation in list(operations.items())[1:]:
        if snapshot(operation()) != expected:
            raise AssertionError(f"{name}: output differs for {key}")
    samples = {key: [] for key in operations}
    for i in range(repeat):
        for key in list(operations)[:: 1 if i % 2 == 0 else -1]:
            start = time.perf_counter_ns()
            value = operations[key]()
            samples[key].append((time.perf_counter_ns() - start) / 1e6)
            if snapshot(value) != expected:
                raise AssertionError(f"{name}: output differs for {key}")
    medians = {k: statistics.median(v) for k, v in samples.items()}
    print(name, " ".join(f"{key}={ms:.3f} ms" for key, ms in medians.items()), file=sys.stderr)
    return {"case": name, "median_ms": medians, "samples_ms": samples}


def column_times(repeat):
    """Isolate column assignment from PDF parsing and layout inference."""
    native = _spatial.accelerator()
    if not native:
        return []
    results = []
    for width in (4, 9, 20):
        guides = [(30.0 * i, 30.0 * i + 6, 30.0 * i + 12) for i in range(width)]
        rows = [
            [grid.Piece(str(r), pdf.Rect(a, r, b, r + 1), a, b, r, 8) for a, _, b in guides]
            for r in range(40)
        ]

        def run(backend, rows=rows, guides=guides):
            columns = (backend.GuideIndex if backend else _spatial.PythonGuideIndex)(guides)
            return tuple(grid._assign(row, guides, 8, columns) for row in rows)

        results.append(
            compare(f"columns-40x{width}", {"python": lambda: run(None), "rust": lambda: run(native)}, repeat)
        )
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, help="another local PaperExtract source root")
    parser.add_argument("--repeat", type=int, default=7)
    parser.add_argument("--pages", type=int, default=5)
    parser.add_argument("--layout", action="store_true", help="include one ruled page with the layout extra")
    args = parser.parse_args()
    if args.repeat < 1 or args.pages < 1:
        parser.error("--pages and --repeat must be positive")
    implementations = {}
    if args.baseline:
        implementations["baseline"] = reference(args.baseline)
    implementations["current"] = paperextract
    results = []
    with redirect_stdout(sys.stderr):
        for kind in ("english", "japanese", "math"):
            data = document(kind, args.pages)
            mode = "reading" if kind == "math" else "auto"
            for call, step in (
                (lambda m, b, mode=mode: m.extract(b, profile=mode), "extract"),
                (read_text, "reader"),
            ):
                operations = {
                    key: lambda mod=mod, call=call, data=data: call(mod, data)
                    for key, mod in implementations.items()
                }
                results.append(compare(f"{kind}-{step}", operations, args.repeat))
        data = document("table", 1)
        with pdf.open(stream=data, filetype="pdf") as doc:
            lines = [
                line
                for block in doc[0].get_text("dict", flags=0)["blocks"]
                for line in block.get("lines", [])
            ]
            area = (40, 89, 544, 689)
            operations = {
                key: lambda mod=mod: mod.tables._coordinate_table(lines, area)
                for key, mod in implementations.items()
            }
            results.append(compare("table-grid", operations, args.repeat))
        results.extend(column_times(args.repeat))
        if args.layout:
            import pymupdf4llm  # noqa: F401

            def layout(mod):
                result = mod.extract(data, tables="all")
                if not result.pages[0].tables or result.pages[0].warnings:
                    raise RuntimeError(f"not a valid table run: {result.pages[0].warnings}")
                return result

            results.append(
                compare(
                    "table-extract",
                    {k: lambda mod=m: layout(mod) for k, m in implementations.items()},
                    args.repeat,
                )
            )
    print(
        json.dumps(
            {
                "python": sys.version.split()[0],
                "pymupdf": pdf.__version__,
                "native": bool(_spatial.accelerator()),
                "pages": args.pages,
                "repeat": args.repeat,
                "results": results,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
