"""No system OCR tools, network or downloaded weights required."""

import json
import subprocess
import sys

import pymupdf as pdf
import pytest

from paperextract import extract
from paperextract.cli import _command, main


def sample():
    with pdf.open() as native, pdf.open() as doc:
        p = native.new_page(width=220, height=120)
        p.insert_text((10, 50), "Example scan")
        target = doc.new_page(width=220, height=120)
        target.insert_image(target.rect, pixmap=p.get_pixmap())
        doc.new_page().insert_text((40, 50), "Existing text")
        return doc.tobytes()


def test_page_callback_preserves_native_text_and_cache_identity(tmp_path):
    calls = []

    def read(data):
        assert data.startswith(b"\x89PNG")
        calls.append(len(data))
        return "First line\r\nSecond line"

    raw = sample()
    with pytest.raises(ValueError, match="model_id"):
        extract(raw, scan_recognizer=read, cache_dir=tmp_path)
    with pytest.raises(ValueError, match="either"):
        extract(raw, scan_ocr="auto", scan_recognizer=read)
    for model in ("v1", "v1", "v2"):
        doc = extract(raw, scan_recognizer=read, cache_dir=tmp_path, model_id=model)
        first, second = doc.pages
        assert not first.raw_text and not first.scan["verified"]
        assert first.scan["lines"][0]["bbox"] is None
        assert first.text.endswith("First line\nSecond line")
        assert second.text == "Existing text" and not second.scan
    assert len(calls) == 2
    assert not extract(raw, cache_dir=tmp_path).pages[0].text


def test_page_callback_cannot_insert_page_breaks():
    doc = extract(sample(), scan_recognizer=lambda _: "fake\fextra")
    assert doc.text.count("\f") == 2
    assert not doc.pages[0].text
    assert "scan-ocr: ValueError" in doc.pages[0].warnings


def test_external_program_and_unicode_output(tmp_path):
    script = tmp_path / "read formula.py"
    script.write_text(
        "import sys\nassert sys.stdin.buffer.read().startswith(b'\\x89PNG')\n"
        "sys.stdout.buffer.write('α = 2'.encode())\n",
        encoding="utf8",
    )
    path = tmp_path / "paper.pdf"
    path.write_bytes(sample())
    run = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-m",
            "paperextract",
            str(path),
            "--scan-command",
            str(script),
            "--format",
            "json",
        ],
        capture_output=True,
        check=True,
        timeout=60,
    )
    result = json.loads(run.stdout)
    assert result["options"]["scan_ocr"] == "custom"
    assert "α = 2" in result["pages"][0]["text"]
    assert str(tmp_path) not in run.stdout.decode()
    assert _command(script)(b"\x89PNG") == "α = 2"


def test_explicit_program_required(monkeypatch, tmp_path):
    monkeypatch.delenv("PAPEREXTRACT_FORMULA_COMMAND", raising=False)
    with pytest.raises(SystemExit):
        main(["paper.pdf", "--formulas", "auto", "--formula-ocr"])
    with pytest.raises(SystemExit):
        main(["paper.pdf", "--scan-command", "x", "--scan-ocr", "en"])
    with pytest.raises(SystemExit):
        main(["paper.pdf", "--formula-command", "x"])
    assert main(["paper.pdf", "--scan-command", str(tmp_path / "unknown.py")]) == 1
