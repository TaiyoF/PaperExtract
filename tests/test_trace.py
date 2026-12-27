"""Block provenance must refer to the actual input and the final, reordered page text."""

import json
import sys

import pymupdf as pdf
import pytest

from paperextract import Document, Page, engine, extract, reading
from paperextract.cli import main
from paperextract.trace import PageTrace


def _write(page, y, *parts):
    x = 40
    for font, size, text, rise in parts:
        page.insert_text((x, y - rise), text, fontname=font, fontsize=size)
        x += pdf.get_text_length(text, fontname=font, fontsize=size)


def _powers():
    with pdf.open() as doc:
        for number in range(3):
            page = doc.new_page()
            page.insert_text((40, 25), "Synthetic journal")
            for y in (240, 110):
                _write(page, y, ("helv", 11, "10", 0), ("helv", 7, "-4", 4))
            page.insert_text((40, 820), f"Report {number + 1}")
        return doc.tobytes()


def _spans(page, rule):
    for block in page.blocks:
        trace = block["trace"]
        assert not trace.get("unmapped")
        for span in trace["spans"]:
            a, b = span["source"]
            x, y = span["output"]
            assert 0 <= a < b <= len(trace["original"])
            assert 0 <= x < y <= len(page.text)
            if span["rule"] == rule:
                yield block["number"], trace["original"][a:b], page.text[x:y], x


@pytest.mark.parametrize("profile", ["native", "reading", "auto"])
def test_default_document_and_cache_remain_separate_from_trace(tmp_path, profile):
    raw = _powers()
    plain = extract(raw, profile=profile, cache_dir=tmp_path)
    traced = extract(raw, profile=profile, trace=True, cache_dir=tmp_path)
    assert len(list(tmp_path.glob("*.json"))) == 2
    assert traced == extract(raw, profile=profile, trace=True, cache_dir=tmp_path)
    assert plain == extract(raw, profile=profile, cache_dir=tmp_path)
    assert traced == Document.from_dict(json.loads(json.dumps(traced.as_dict())))
    record = traced.as_dict()
    assert record["options"].pop("trace") is True
    for page in record["pages"]:
        for block in page["blocks"]:
            trace = block.pop("trace")
            assert trace["original"] == block["text"]
            assert bool(trace["spans"]) != block["margin"]
    assert record == plain.as_dict()
    for page in traced.pages:
        if profile == "reading":
            assert page.text == "10-⁴\n\n10-⁴"
            assert list(_spans(page, "superscript")) == [(1, "4", "⁴", 9), (2, "4", "⁴", 3)]
        else:
            assert page.text == "10⁻⁴\n10⁻⁴"
            assert list(_spans(page, "superscript")) == [
                (1, "-", "⁻", 2),
                (1, "4", "⁴", 3),
                (2, "-", "⁻", 7),
                (2, "4", "⁴", 8),
            ]


def test_normal_extraction_does_not_load_diagnostics(monkeypatch):
    monkeypatch.setitem(sys.modules, "paperextract.trace", None)
    plain = extract(_powers(), profile="reading")
    assert "trace" not in plain.options
    assert all("trace" not in b for p in plain.pages for b in p.blocks)


def test_raised_digits_and_math_ranges_follow_repeated_reordered_lines():
    with pdf.open() as doc:
        page = doc.new_page()
        for y in (250, 100):
            _write(
                page,
                y,
                ("helv", 11, "Sample ", 0),
                ("japan", 11, "α", 0),
                ("helv", 7, "2", 4),
                ("helv", 11, " and words", 0),
            )
        _write(
            page, 180, ("helv", 11, "x", 0), ("helv", 7, "2", 4), ("helv", 11, " + y", 0), ("helv", 7, "2", 4)
        )
        pg = extract(doc.tobytes(), profile="reading", trace=True).pages[0]
    assert pg.text == "Sample α^{2} and words\n\nx² + y²\n\nSample α^{2} and words"
    assert list(_spans(pg, "superscript")) == [(2, "2", "²", 25), (2, "2", "²", 30)]
    assert list(_spans(pg, "math-range")) == [(0, "α2", "α^{2}", 40), (1, "α2", "α^{2}", 7)]
    assert list(_spans(pg, "math-superscript")) == [(0, "2", "^{2}", 41), (1, "2", "^{2}", 8)]


def test_fraction_tracks_each_denominator_fragment_across_blocks():
    with pdf.open() as doc:
        page = doc.new_page(width=500, height=700)
        page.insert_text((40, 100), "Opening.")
        page.draw_line((150, 180), (200, 180))
        page.insert_text((170, 176), "2", fontname="symb", fontsize=12)
        page.insert_text((40, 400), "Following.")  # break the PDF block, not the fraction
        page.insert_text((181, 192), "4", fontname="symb", fontsize=12)
        page.insert_text((152, 192), "3+", fontsize=12)
        pg = extract(doc.tobytes(), profile="reading", trace=True).pages[0]
    formula = r"\frac{2}{3+4}"
    assert pg.text == f"Opening.\n\n{formula}\n\nFollowing."
    assert list(_spans(pg, "display-formula")) == [
        (1, "2", formula, 10),
        (3, "4", formula, 10),
        (3, "3+", formula, 10),
    ]


def test_stacked_eta_reorders_across_blocks_without_shifting_following_offsets():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 275), "η", fontname="japan", fontsize=11)
        page.insert_text((51, 271), "2", fontsize=7)
        page.insert_text((51, 278), "p", fontsize=7)
        page.insert_text((56, 275), "= .34", fontsize=11)
        page.insert_text((40, 340), "Later.")
        pg = extract(doc.tobytes(), profile="native", trace=True).pages[0]
    assert pg.text == "ηₚ²= .34\nLater."
    assert list(_spans(pg, "stacked-eta")) == [(0, "η2", "ηₚ²", 0), (1, "p", "ηₚ²", 0)]
    assert list(_spans(pg, "native"))[-1] == (2, "Later.", "Later.", 9)


def test_original_glyph_text_requires_same_block_and_geometry():
    with pdf.open() as original, pdf.open() as corrected:
        for doc, text, y in [(original, "A>B", 210), (corrected, "A=B", 300)]:
            page = doc.new_page()
            page.insert_text((40, 110), text, fontname="cour")
            page.insert_text((40, y), "Shifted")
        (pg,) = engine._extract_pages(corrected, original, "native", trace=True)
    assert pg.raw_text == "A>B\nShifted\n"
    assert pg.text == "A=B\nShifted"
    first, shifted = (block["trace"] for block in pg.blocks)
    assert first["original"] == "A>B\n"
    assert first["spans"][-1] == {"rule": "glyph-map", "source": [1, 2], "output": [1, 2]}
    assert shifted["original"] is None
    assert shifted["spans"][0]["source"] is None


def test_vertical_japanese_trace_and_cli(tmp_path):
    source = tmp_path / "synthetic.pdf"
    target = tmp_path / "out.json"
    with pdf.open() as doc:
        page = doc.new_page()
        for x, label in [(65, "二番目の列です"), (320, "一番目の列です")]:
            page.insert_text((x, 50), label, rotate=270, fontname="japan")
        doc.save(source)
    assert main([str(source), "--trace", "--format", "json", "-o", str(target)]) == 0
    pg = Document.from_dict(json.loads(target.read_bytes())).pages[0]
    assert pg.text == "一番目の列です\n二番目の列です"
    assert list(_spans(pg, "vertical")) == [
        (0, "二番目の列です", "二番目の列です", 8),
        (1, "一番目の列です", "一番目の列です", 0),
    ]
    with pytest.raises(SystemExit, match="2"):
        main([str(source), "--trace"])


def test_actualtext_note_above_math_does_not_inherit_the_equation():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 95), "1", fontsize=6)
        ref = page.get_contents()[-1]
        doc.update_stream(ref, b"/Span << /ActualText <FEFF0004> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC")
        page.insert_text((44, 100), "α", fontname="japan")
        page.insert_text((55, 96), "2", fontsize=7)
        page.insert_text((59, 100), " > 0 and prose.")
        data = doc.tobytes()
    pg = extract(data, profile="reading", trace=True).pages[0]
    assert pg.text == extract(data, profile="reading").pages[0].text == "¹ α^{2} > 0 and prose."
    # MuPDF may put the marker and the formula in the same source block.
    # Derive the block IDs and exact source offsets from the untouched PDF.
    with pdf.open(stream=data, filetype="pdf") as original:
        blocks = original[0].get_text("blocks", sort=False)
    assert [b[4] for b in blocks] in (["\x04\n", "α2 > 0 and prose.\n"], ["\x04α2 > 0 and prose.\n"])
    assert [b["trace"]["original"] for b in pg.blocks] == [b[4] for b in blocks]
    for rule, token, output, start in [("note-marker", "\x04", "¹", 0), ("math-range", "α2", "α^{2}", 2)]:
        (source,) = [b for b in blocks if token in b[4]]
        assert list(_spans(pg, rule)) == [(source[5], token, output, start)]
        (block,) = [b for b in pg.blocks if b["number"] == source[5]]
        (span,) = [s for s in block["trace"]["spans"] if s["rule"] == rule]
        offset = source[4].index(token)
        assert span["source"] == [offset, offset + len(token)]
        assert span["output"] == [start, start + len(output)]


def test_ligature_expansion_and_a_following_superscript_use_distinct_offsets():
    with pdf.open() as doc:
        page = doc.new_page()
        writer = pdf.TextWriter(page.rect)
        font = pdf.Font("tiro")
        _, (x, _) = writer.append((40, 100), "deﬁne x", font=font, fontsize=11)
        writer.append((x, 96), "2", font=font, fontsize=7)
        writer.write_text(page)
        pg = extract(doc.tobytes(), profile="reading", trace=True).pages[0]
    assert pg.text == "define x²"
    assert list(_spans(pg, "ligature")) == [(0, "ﬁ", "fi", 2)]
    assert list(_spans(pg, "superscript")) == [(0, "2", "²", 8)]


def test_hyphen_wrap_and_literal_underscore_do_not_hide_math_in_next_line():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 100), "This is an experimental setting with experi-")
        _write(
            page,
            116,
            ("helv", 11, "mental var_a and ", 0),
            ("japan", 11, "α", 0),
            ("helv", 7, "2", 4),
            ("helv", 11, " and x", 0),
            ("helv", 7, "2", 4),
        )
        pg = extract(doc.tobytes(), profile="reading", trace=True).pages[0]
    assert pg.text == "This is an experimental setting with experimental var_a and α^{2} and x²"
    assert [s[1:3] for s in _spans(pg, "math-range")] == [("α2", "α^{2}")]
    assert [s[1:3] for s in _spans(pg, "superscript")] == [("2", "²")]


def test_joined_limits_do_not_attribute_a_later_variable_to_the_upper_limit():
    rows = [
        reading.Line(20, 40, 50, 50, "∑^{n}", 10, 0, 0, ranges=((0, 5),)),
        reading.Line(51, 40, 90, 52, "_{i} x", 10, 0, 1, ranges=((0, 4), (5, 6))),
    ]
    blocks = [{"number": i, "text": raw, "margin": False} for i, raw in enumerate(("∑n\n", "i x\n"))]
    trace = PageTrace()
    for line in rows:
        trace.line(line, "tx-math")
    (result,) = reading.combine_limits(rows, on_merge=trace.merge)
    trace.row(result)
    page = Page(1, "", 600, 800, 0, "reading", "∑n\ni x\n", result.text, blocks)
    trace.finish(page, [], None, "", None)
    assert list(_spans(page, "math-range")) == [(0, "∑n", "∑^{n}", 0), (1, "i", "_{i}", 5), (1, "x", "x", 10)]
