"""An explicit, content-addressed cache. Never trust a partial or stale result."""

import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile

from .document import SCHEMA, Document


def _pack(data):
    return json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


class Cache:
    def __init__(self, folder, digest, engine, options):
        self.identity = [SCHEMA, digest, engine, options]
        self.path = Path(folder) / (sha256(_pack(self.identity)).hexdigest() + ".json")

    def conflicts_with(self, source):
        if self.path.is_symlink() or self.path.resolve() == source.resolve():
            return True
        return self.path.exists() and self.path.samefile(source)

    def load(self):
        try:
            blob = json.loads(self.path.read_bytes())
            data = blob["document"]
            if blob["checksum"] != sha256(_pack(data)).hexdigest():
                return None
            if [data[k] for k in ("schema", "sha256", "engine", "options")] != self.identity:
                return None
            return Document.from_dict(data)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None

    def save(self, doc):
        # Transient errors should be retried on the next call.
        if doc.warnings or any(":" in w or w.endswith("unavailable") for p in doc.pages for w in p.warnings):
            return
        folder = self.path.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        data = doc.as_dict()
        payload = _pack({"document": data, "checksum": sha256(_pack(data)).hexdigest()})
        name = None
        try:
            with NamedTemporaryFile(dir=folder, delete=False) as temp:
                name = Path(temp.name)
                temp.write(payload)
            os.replace(name, self.path)
        finally:
            if name is not None:
                name.unlink(missing_ok=True)
