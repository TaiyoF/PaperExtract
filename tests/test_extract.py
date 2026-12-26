import hashlib
import json
import subprocess
import sys

import pymupdf as pdf
import pytest

from paperextract import Document, extract


def sample():
    with pdf.open() as doc:
        for number in range(1, 5):
            page = doc.new_page()
            page.insert_text((40, 36), f"Repeated header {number}")
            if number != 2:
                page.insert_text((40, 130), f"Actual paragraph {number}.")
                page.insert_text((40, 154), "A second ordinary sentence.")
            page.insert_text((50, 823), f"Volume 12 | {number}")
        doc.set_page_labels([{"startpage": 0, "prefix": "X-", "style": "D", "firstpagenum": 5}])
        return doc.tobytes()


def test_headers_labels_blank_pages_and_text_positions():
    raw = sample()
    result = extract(raw)
    assert result.sha256 == hashlib.sha256(raw).hexdigest()
    assert [p.label for p in result.pages] == ["X-5", "X-6", "X-7", "X-8"]
    assert all("header" not in p.text and "header" in p.raw_text for p in result.pages)
    assert result.pages[1].text == ""
    assert {"only-margins", "no-text"} <= set(result.pages[1].warnings)
    assert result.pages[1].blocks[0]["margin"]
    assert result.pages[0].blocks[0]["directions"] == [[1, 0]]
    assert result.text.count("\f") == 4
    assert "Actual paragraph 3." in result.text
    lines = result.text.split("\n")
    for p in result.as_dict()["pages"]:
        start, end = p["start_line"], p["end_line"]
        assert "\n".join(lines[start - 1 : end]).lstrip("\f") == p["text"]
    assert Document.from_dict(json.loads(json.dumps(result.as_dict()))) == result


def test_never_remove_a_title_just_because_it_is_at_the_top():
    with pdf.open() as doc:
        pg = doc.new_page()
        pg.insert_text((40, 48), "Title at the top")
        pg.set_rotation(90)
        result = extract(doc.tobytes())
    assert result.pages[0].rotation == 90
    assert "Title at the top" in result.text
    assert result.pages[0].width < result.pages[0].height


def test_native_auto_and_reading_are_explicit():
    with pdf.open() as d:
        page = d.new_page()
        page.insert_text((30, 100), "日本語で書かれた論文の本文を読む。", fontname="japan")
        data = d.tobytes()
    assert extract(data).pages[0].method == "reading"
    assert extract(data, profile="native").pages[0].method == "native"
    assert extract(sample(), profile="reading").pages[0].method == "reading"
    with pytest.raises(ValueError):
        extract(data, profile="exx")


def test_corrupt_encrypted_and_empty():
    with pytest.raises(ValueError):
        extract(b"")
    with pytest.raises((pdf.FileDataError, ValueError, RuntimeError)):
        extract(b"not a PDF")
    with pdf.open(stream=sample(), filetype="pdf") as d:
        secured = d.tobytes(encryption=pdf.PDF_ENCRYPT_AES_256, user_pw="fixture", owner_pw="owner")
    with pytest.raises(ValueError, match="encrypted"):
        extract(secured)


def test_cache_identity_integrity_and_opt_in(tmp_path):
    raw = sample()
    path = tmp_path / "paper.pdf"
    path.write_bytes(raw)
    extract(path)
    assert list(tmp_path.iterdir()) == [path]
    cache = tmp_path / "cache"
    first = extract(path, cache_dir=cache)
    (entry,) = cache.glob("*.json")
    record = json.loads(entry.read_bytes())
    record["document"]["pages"][0]["text"] = "stale"
    entry.write_text(json.dumps(record), encoding="utf8")
    assert extract(path, cache_dir=cache) == first
    assert Document.from_dict(json.loads(entry.read_bytes())["document"]) == first
    assert extract(path, cache_dir=cache) == first
    extract(raw, cache_dir=cache, correct_symbols=False)
    extract(raw, cache_dir=cache, profile="reading")
    assert len(list(cache.glob("*.json"))) == 3
    assert path.read_bytes() == raw
    with pytest.raises(ValueError, match="model_id"):
        extract(raw, cache_dir=cache, formulas="all", recognizer=lambda _: "x")


def test_cli_bundle_and_no_overwrite(tmp_path):
    path = tmp_path / "論文 1.pdf"
    raw = sample()
    path.write_bytes(raw)
    out = tmp_path / "new folder"
    cmd = [
        sys.executable,
        "-I",
        "-X",
        "utf8",
        "-m",
        "paperextract",
        "--format",
        "bundle",
        "-o",
        str(out),
        "--",
        str(path),
    ]
    run = subprocess.run(cmd, cwd=tmp_path, capture_output=True, check=False, timeout=45)
    assert run.returncode == 0, run.stderr.decode()
    record = json.loads((out / "document.json").read_bytes())
    txt = (out / "body.txt").read_bytes()
    assert record["text_sha256"] == hashlib.sha256(txt).hexdigest()
    assert b"\r" not in txt and txt.count(b"\f") == 4
    assert (out / "body.md").read_text(encoding="utf8").count("## PDF ") == 4
    again = subprocess.run(cmd, cwd=tmp_path, capture_output=True, check=False, timeout=45)
    assert again.returncode != 0 and (out / "body.txt").read_bytes() == txt
    assert path.read_bytes() == raw
