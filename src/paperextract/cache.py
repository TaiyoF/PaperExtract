"""An explicit, content-addressed cache. Never trust a partial or stale result."""

import json
import os
from functools import cache
from hashlib import sha256
from importlib.machinery import EXTENSION_SUFFIXES
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile

from ._spatial import accelerator
from .document import SCHEMA, Document

# The cache contains one PDF result. Any changed stage invalidates the whole
# record. Companions, review and CLI rendering happen after that boundary.
RULE_INPUTS = {
    "document": ("__init__", "document", "engine", "cache", "trace"),
    "glyphs": ("glyphs", "winansi"),
    "reading": ("prose", "reading", "reading_order"),
    "math": ("paper_math", "formula_layout", "formulas"),
    "tables": ("tables", "grid"),
    "geometry": ("_layout", "_spatial"),
    "scan": ("scans",),
}


def _pack(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


@cache
def _rules(native_path=None):
    """Fingerprint the installed sources once per process, only when caching."""
    result = {}
    try:
        package = files(__package__)
        for stage, names in RULE_INPUTS.items():
            digest = sha256()
            for name in names:
                source = package.joinpath(name + ".py").read_bytes().replace(b"\r\n", b"\n")
                digest.update(name.encode() + b"\0" + sha256(source).digest())
            result[stage] = digest.hexdigest()
        if native_path is not None:
            # A repaired wheel must not inherit a previous binary's result.
            # Maturin installs either the extension itself or a package shim.
            binary = Path(native_path)
            if binary.name == "__init__.py":
                candidates = [
                    p for p in binary.parent.iterdir() if p.name.endswith(tuple(EXTENSION_SUFFIXES))
                ]
                if len(candidates) != 1:
                    return None
                binary = candidates[0]
            result["accelerator"] = sha256(binary.read_bytes()).hexdigest()
    except (OSError, KeyError, TypeError, AttributeError, ImportError):
        # A source-free distribution cannot prove that a record is reusable.
        return None
    return result


class Cache:
    def __init__(self, folder, digest, engine, options):
        self.identity = [SCHEMA, digest, engine, options]
        backend = accelerator()
        self.rules = _rules(backend.__file__ if backend is not None else None)
        key = sha256(_pack([self.identity, self.rules])).hexdigest()
        self.path = Path(folder) / (key + ".json")

    def conflicts_with(self, source):
        if self.path.is_symlink() or self.path.resolve() == source.resolve():
            return True
        return self.path.exists() and self.path.samefile(source)

    def load(self):
        if self.rules is None:
            return None
        try:
            blob = json.loads(self.path.read_bytes())
            data = blob["document"]
            if (
                blob["rules"] != self.rules
                or blob["checksum"] != sha256(_pack([self.rules, data])).hexdigest()
            ):
                return None
            if [data[k] for k in ("schema", "sha256", "engine", "options")] != self.identity:
                return None
            return Document.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def save(self, doc):
        if self.rules is None:
            return
        # Transient errors should be retried on the next call.
        if doc.warnings or any(":" in w or w.endswith("unavailable") for p in doc.pages for w in p.warnings):
            return
        folder = self.path.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = doc.as_dict()
        checksum = sha256(_pack([self.rules, data])).hexdigest()
        payload = _pack({"rules": self.rules, "document": data, "checksum": checksum})
        name = None
        try:
            with NamedTemporaryFile(dir=folder, delete=False) as temp:
                name = Path(temp.name)
                temp.write(payload)
            os.replace(name, self.path)
        finally:
            if name is not None:
                name.unlink(missing_ok=True)
