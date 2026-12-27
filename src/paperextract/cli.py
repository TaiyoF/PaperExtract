"""Command-line interface for page-addressable PDF extraction."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

from . import __version__, extract


def _command(path):
    """Run an explicitly selected adapter with PNG stdin, without a shell."""
    if path is None:
        return None
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise ValueError("Expected an OCR program file")
    if path.suffix.lower() == ".py":
        command = [sys.executable, "-I", "-B", str(path)]
    elif path.suffix.lower() in {".bat", ".cmd"} or not os.access(path, os.X_OK):
        raise ValueError("Use a Python script or an executable OCR program")
    else:
        command = [str(path)]

    def recognize(png):
        result = subprocess.run(
            command, input=png, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=120, check=True
        )
        return result.stdout.decode("utf-8").strip()

    return recognize


def _bundle(doc, destination: Path):
    if destination.exists() or destination.is_symlink():
        raise FileExistsError(f"output already exists: {destination}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".paperextract-", dir=destination.parent) as temp:
        staged = Path(temp, "result")
        staged.mkdir()
        (staged / "body.txt").write_bytes(doc.text.encode("utf-8"))
        (staged / "body.md").write_bytes(doc.markdown.encode("utf-8"))
        (staged / "document.json").write_bytes(_json(doc))
        staged.rename(destination)


def _json(doc):
    return (
        json.dumps(doc.as_dict(), ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Extract a local PDF. Plain text keeps physical page breaks."
    )
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("pdf", type=Path)
    parser.add_argument("--profile", choices=("auto", "native", "reading"), default="auto")
    parser.add_argument("--format", choices=("text", "markdown", "json", "bundle"), default="text")
    parser.add_argument("--output", "-o", type=Path, help="New file or, for a bundle, a new folder")
    for mode in ("tables", "formulas"):
        parser.add_argument("--" + mode, choices=("off", "auto", "all"), default="off")
    parser.add_argument("--formula-command", type=Path, help="PNG to LaTeX adapter, via stdin and stdout")
    parser.add_argument("--formula-ocr", action="store_true", help="Use PAPEREXTRACT_FORMULA_COMMAND")
    parser.add_argument("--scan-command", type=Path, help="PNG to plain text adapter, via stdin and stdout")
    parser.add_argument("--model-id", help="Version of the configured OCR adapters for caching")
    parser.add_argument("--no-symbol-fixes", action="store_true")
    parser.add_argument("--trace", action="store_true", help="Include block-to-body spans in JSON")
    parser.add_argument(
        "--scan-ocr",
        choices=("off", "auto", "ja", "en"),
        default="off",
        help="Use Windows OCR on empty image pages, marking estimates explicitly",
    )
    parser.add_argument(
        "--companion",
        action="append",
        type=Path,
        default=[],
        help="Check a local JATS, HTML or LaTeX source against the PDF. May repeat.",
    )
    parser.add_argument(
        "--cache-dir", type=Path, help="Opt in to local caching of extracted text and regions"
    )
    parser.add_argument("--review", choices=("docling",), help="Compare flagged pages with offline Docling")
    opts = parser.parse_args(argv)
    if opts.format == "bundle" and not opts.output:
        parser.error("--format bundle requires --output")
    if opts.formula_ocr and not opts.formula_command:
        opts.formula_command = os.environ.get("PAPEREXTRACT_FORMULA_COMMAND")
        if not opts.formula_command:
            parser.error("Specify --formula-command PATH or set PAPEREXTRACT_FORMULA_COMMAND")
    if opts.formula_command and opts.formulas == "off":
        parser.error("--formula-command requires --formulas auto or all")
    if opts.scan_command and opts.scan_ocr != "off":
        parser.error("Choose either --scan-command or --scan-ocr")
    if opts.review and opts.format not in ("bundle", "json"):
        parser.error("--review requires --format json or bundle")
    if opts.trace and opts.format not in ("bundle", "json"):
        parser.error("--trace requires --format json or bundle")
    if opts.companion and opts.format == "text":
        parser.error("Use bundle, json or markdown to see companion evidence")
    try:
        if opts.output and (opts.output.exists() or opts.output.is_symlink()):
            raise FileExistsError(f"output already exists: {opts.output}")
        # Parser diagnostics must not corrupt the UTF-8 stream used by the caller.
        with redirect_stdout(sys.stderr):
            recognizer = _command(opts.formula_command)
            doc = extract(
                opts.pdf,
                profile=opts.profile,
                tables=opts.tables,
                formulas=opts.formulas,
                correct_symbols=not opts.no_symbol_fixes,
                recognizer=recognizer,
                model_id=opts.model_id,
                scan_recognizer=_command(opts.scan_command),
                scan_ocr=opts.scan_ocr,
                companions=opts.companion,
                cache_dir=opts.cache_dir,
                trace=opts.trace,
            )
            if opts.review:
                from .review import review

                review(doc, opts.pdf)
        if opts.format == "bundle":
            _bundle(doc, opts.output)
        else:
            payload = (
                _json(doc)
                if opts.format == "json"
                else (doc.markdown if opts.format == "markdown" else doc.text).encode("utf-8")
            )
            if opts.output:
                with opts.output.open("xb") as f:
                    f.write(payload)
            else:
                sys.stdout.buffer.write(payload)
        for issue in doc.warnings:
            print(f"paperextract: {issue}", file=sys.stderr)
        for p in doc.pages:
            if p.warnings:
                print(f"paperextract: p{p.number}: {', '.join(p.warnings)}", file=sys.stderr)
    except (OSError, ValueError, RuntimeError, ImportError) as exc:
        print(f"paperextract: {exc}", file=sys.stderr)
        return 1
    return 0
