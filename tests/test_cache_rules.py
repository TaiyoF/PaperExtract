"""A different extraction rule must invalidate even a correctly checksummed cached PDF."""

import inspect
import json
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pymupdf as pdf

import paperextract
from paperextract import cache, engine
from paperextract._spatial import accelerator

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "src" / "paperextract"


def test_changed_rule_without_release_bump_recomputes_the_same_pdf(tmp_path):
    # Start fresh interpreters, just as when switching wheels. Keep the installed
    # package and the working tree untouched, including their bytecode caches.
    package = tmp_path / "paperextract"
    shutil.copytree(PACKAGE, package, ignore=shutil.ignore_patterns("__pycache__"))
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 90), "10")
        page.insert_text((40 + pdf.get_text_length("10"), 86), "-4", fontsize=7)
        doc.save(tmp_path / "input.pdf")

    def read():
        script = """
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path.cwd()))
import paperextract
assert pathlib.Path(paperextract.__file__).parent == pathlib.Path.cwd() / "paperextract"
doc = paperextract.extract("input.pdf", profile="native", cache_dir="cache", correct_symbols=False)
print(json.dumps([doc.engine, doc.options, doc.pages[0].text]))
"""
        return json.loads(
            subprocess.check_output([sys.executable, "-IB", "-X", "utf8", "-c", script], cwd=tmp_path)
        )

    engine, options, before = read()
    assert before == "10⁻⁴"
    cache = tmp_path / "cache"
    (old,) = cache.glob("*.json")
    with (package / "tables.py").open("a", encoding="utf-8") as stream:
        stream.write('\n_EXPONENTS[ord("-")] = ord("-")\n')
    assert read() == [engine, options, "10-⁴"]
    (new,) = set(cache.glob("*.json")) - {old}
    # Renaming a valid but obsolete record must not bypass the identity check.
    shutil.copyfile(old, new)
    assert read() == [engine, options, "10-⁴"]


def test_release_versions_agree():
    metadata = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))
    lock = tomllib.loads((ROOT / "uv.lock").read_text("utf-8"))
    (package,) = (p for p in lock["package"] if p["name"] == "paperextract")
    assert package["version"] == metadata["project"]["version"] == paperextract.__version__
    native = ROOT / "native"
    metadata = tomllib.loads((native / "pyproject.toml").read_text("utf-8"))
    cargo = tomllib.loads((native / "Cargo.toml").read_text("utf-8"))
    lock = tomllib.loads((native / "Cargo.lock").read_text("utf-8"))
    (package,) = (p for p in lock["package"] if p["name"] == "paperextract-accel")
    assert package["version"] == metadata["project"]["version"] == cargo["package"]["version"]


def test_every_extraction_argument_has_a_cache_policy(tmp_path):
    options = {
        "profile": "reading",
        "tables": "auto",
        "formulas": "auto",
        "correct_symbols": False,
        "trace": True,
        "figures": True,
        "model_id": "test-v2",
    }
    adapters = {"recognizer": lambda png: "", "scan_recognizer": lambda png: ""}
    separate = {"source", "cache_dir", "companions"}
    assert set(inspect.signature(paperextract.extract).parameters) == (
        set(options) | set(adapters) | separate | {"scan_ocr"}
    )
    with pdf.open() as doc:
        doc.new_page().insert_text((40, 80), "A single line.")
        raw = doc.tobytes()
    result = paperextract.extract(raw, **options, **adapters, cache_dir=tmp_path)
    assert result.options == {**options, "ocr": True, "scan_ocr": "custom"}
    windows = paperextract.extract(raw, scan_ocr="ja", cache_dir=tmp_path)
    assert windows.options["scan_ocr"] == "ja" and "scan_ocr" in windows.engine


def test_every_package_module_has_a_cache_policy():
    after_extraction = {"__main__", "blocks", "cli", "companions", "document_blocks", "mathcheck", "review"}
    inputs = [name for names in cache.RULE_INPUTS.values() for name in names]
    assert len(inputs) == len(set(inputs))
    assert not after_extraction.intersection(inputs)
    modules = {path.relative_to(PACKAGE).with_suffix("").as_posix() for path in PACKAGE.rglob("*.py")}
    assert modules == set(inputs) | after_extraction


def test_unchanged_rules_hit_but_unavailable_sources_disable_reuse(tmp_path, monkeypatch):
    with pdf.open() as doc:
        doc.new_page().insert_text((40, 90), "Same PDF")
        data = doc.tobytes()
    expected = paperextract.extract(data, cache_dir=tmp_path)
    calls = []
    parse = engine._extract_pages

    def count(*args, **kwargs):
        calls.append(1)
        return parse(*args, **kwargs)

    monkeypatch.setattr(engine, "_extract_pages", count)
    assert paperextract.extract(data, cache_dir=tmp_path) == expected
    assert not calls
    cache._rules.cache_clear()
    try:
        monkeypatch.setattr(cache, "files", lambda package: tmp_path)
        assert paperextract.extract(data, cache_dir=tmp_path) == expected
        assert calls == [1]
        assert len(list(tmp_path.glob("*.json"))) == 1
    finally:
        cache._rules.cache_clear()


def test_cache_identifies_the_loaded_geometry_binary(tmp_path):
    entry = cache.Cache(tmp_path, "synthetic", {}, {})
    assert entry.rules is not None
    assert ("accelerator" in entry.rules) == (accelerator() is not None)


def test_cache_unsupported_resource_loader_does_not_break_extraction(monkeypatch):
    def unavailable(package):
        raise TypeError("no resources for this loader")

    monkeypatch.setattr(cache, "files", unavailable)
    assert cache._rules.__wrapped__() is None
