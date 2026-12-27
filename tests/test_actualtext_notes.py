"""Read verified raised note digits without treating a damaged PDF map as a numeral."""

import importlib
import json
import shutil
import sys
from copy import deepcopy
from pathlib import Path

import pymupdf as pdf
import pytest

from paperextract import READING_API, Document, extract, iter_blocks, reading, reading_order
from paperextract.cli import main


def _pdf(*, mark="1", rise=5, size=6, actual="\x04", x=44, prefix="", text="α", tail=" > 0 and prose."):
    with pdf.open() as doc:
        page = doc.new_page()
        if prefix:
            page.insert_text((40 - pdf.get_text_length(prefix), 100), prefix)
        page.insert_text((40, 100 - rise), mark, fontsize=size)
        if actual is not None:
            ref = page.get_contents()[-1]
            encoded = actual.encode("utf-16-be").hex().encode("ascii")
            doc.update_stream(
                ref, b"/Span << /ActualText <FEFF" + encoded + b"> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC"
            )
        if text:
            page.insert_text((x, 100), text, fontname="japan")
            page.insert_text((x + 11, 96), "2", fontsize=7)
            if tail:
                page.insert_text((x + 15, 100), tail)
        return doc.tobytes()


@pytest.mark.parametrize("rise", [4.3, 5])
@pytest.mark.parametrize(("mark", "raised"), [("1", "¹"), ("8", "⁸")])
def test_real_note_and_math_remain_separate_across_block_layouts(rise, mark, raised):
    raw = _pdf(rise=rise, mark=mark)
    expected = raised + " α^{2} > 0 and prose."
    with pdf.open(stream=raw, filetype="pdf") as original:
        page = original[0]
        evidence = {b[5]: b for b in page.get_text("blocks", sort=False)}
        source_text = page.get_text("text", sort=False)
        groups = []
        assert reading.paragraphs(page, set(), groups) == expected
        ((line,),) = groups
        assert line.ranges == ((2, 7),)
        assert line.text[slice(*line.ranges[0])] == "α^{2}"
        assert line.x == 40 and line.right == pytest.approx(132.69, abs=0.02)
        rows = list(reading.lines(page, set()))
        untouched = deepcopy(rows)
        assert reading_order.assemble_paragraphs(page, rows, [], {}, reading.restore_formulas) == expected
        assert rows == untouched
        assert READING_API == reading_order.ACTUALTEXT_NOTES_VERSION == 1
    doc = extract(raw, profile="reading", trace=True)
    pg = doc.pages[0]
    assert pg.raw_text == source_text and pg.raw_text.count("\x04") == 1
    assert pg.text == expected == extract(raw, profile="reading").pages[0].text
    assert pg.number == 1 and pg.method == "reading" and not pg.warnings
    assert Document.from_dict(doc.as_dict()) == doc
    assert extract(raw, profile="native").pages[0].text == source_text.rstrip("\n")
    events = []
    for block in pg.blocks:
        recorded = evidence[block["number"]]
        assert block["bbox"] == list(recorded[:4])
        assert block["text"] == block["trace"]["original"] == recorded[4]
        for span in block["trace"]["spans"]:
            if span["rule"] in ("note-marker", "math-range", "math-superscript"):
                events.append((span["rule"], recorded[4][slice(*span["source"])], span["output"]))
    assert events == [
        ("note-marker", "\x04", [0, 1]),
        ("math-range", "α2", [2, 7]),
        ("math-superscript", "2", [3, 7]),
    ]


@pytest.mark.parametrize(
    "options",
    [
        {"rise": 0},
        {"size": 11},
        {"mark": "a"},
        {"x": 54},
        {"prefix": "10", "text": ""},
    ],
)
def test_no_invention_without_a_raised_numeric_note_and_neighbor(options):
    raw = _pdf(**options)
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert "\x04" in pg.raw_text and "\x04" in pg.text and "check-glyphs" in pg.warnings
    assert all(s["rule"] != "note-marker" for b in pg.blocks for s in b["trace"]["spans"])


def test_real_superscript_without_a_broken_mapping_keeps_its_original_rule():
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 100), "10")
        page.insert_text((40 + pdf.get_text_length("10"), 96), "4", fontsize=7)
        raw = doc.tobytes()
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert pg.text == "10⁴" and pg.raw_text == "104\n"
    assert [s["rule"] for s in pg.blocks[0]["trace"]["spans"]] == ["reading", "superscript"]


def _word_note(prev="The word", suffix="is 5", digit="1", base_size=11, after=False, cjk=False, ris=5, dx=4):
    font = "japan" if cjk else "helv"
    with pdf.open() as d:
        p = d.new_page()
        x = 130

        def base():
            p.insert_text(
                (x - pdf.get_text_length(prev, fontname=font, fontsize=base_size), 100),
                prev,
                fontsize=base_size,
                fontname=font,
            )

        if prev and not after:
            base()
        p.insert_text((x, 100 - ris), digit, fontsize=6)
        r = p.get_contents()[-1]
        d.update_stream(r, b"/Span << /ActualText <FEFF0004> >> BDC\n" + d.xref_stream(r) + b"\nEMC")
        p.insert_text((x + dx, 100), suffix, fontname=font, fontsize=11)
        if after:
            base()
        return d.tobytes()


@pytest.mark.parametrize(("prefix", "rise"), [("", 4.3), ("", 5), ("The word", 5), ("The word", 6)])
def test_inferred_space_after_note_uses_the_first_printed_letter(prefix, rise):
    # A gap of 3.064 pt. MuPDF may put its inferred space in a separate
    # span or borrow the marker baseline for the following span.
    raw = _word_note(prefix, "people changed", ris=rise, dx=6.4)
    expected = prefix + "¹ people changed"
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert pg.text == expected == extract(raw, profile="reading").pages[0].text
    with pdf.open(stream=raw, filetype="pdf") as doc:
        page = doc[0]
        assert pg.raw_text == page.get_text("text", sort=False)
        assert reading.paragraphs(page, set()) == expected
        rows = reading_order.repair_note_markers(page, list(reading.lines(page, set())))
        if prefix:
            assert rows[-1].x == pytest.approx(136.4)
            assert rows[-1].y == pytest.approx(88.175, abs=0.01)
    assert not pg.warnings
    assert [
        (b["trace"]["original"][slice(*s["source"])], s["output"])
        for b in pg.blocks
        for s in b["trace"]["spans"]
        if s["rule"] == "note-marker"
    ] == [("\x04", [len(prefix), len(prefix) + 1])]


def _tilted(angle):
    with pdf.open() as d:
        p = d.new_page()
        pt = pdf.Point(50, 100)
        p.insert_text(pt, "Is this right", morph=(pt, pdf.Matrix(angle)))
        ref = p.get_contents()[-1]
        bad = "Is\x07this right".encode("utf-16-be").hex().encode()
        d.update_stream(
            ref, b"/Span << /ActualText <FEFF" + bad + b"> >> BDC\n" + d.xref_stream(ref) + b"\nEMC"
        )
        return d.tobytes()


@pytest.mark.parametrize(
    "previous, following, expected",
    [
        ("The word", "is 5", "The word¹ is 5"),
        ("The word", ", p = .03", "The word¹, p = .03"),
        ("The word", "2019 data show", "The word¹ 2019 data show"),
        ("Since 2019", "people changed", "Since 2019¹ people changed"),
        ("Take vitamin C", "people changed", "Take vitamin C¹ people changed"),
        ("The word", "(5)", "The word¹ (5)"),
        ("この研究", "は", "この研究¹は"),
    ],
)
def test_a_verified_note_survives_short_or_numeric_following_prose(previous, following, expected):
    raw = _word_note(previous, following, cjk=not previous.isascii())
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert pg.text == expected
    assert "\x04" in pg.raw_text and not pg.warnings
    with pdf.open(stream=raw, filetype="pdf") as doc:
        assert reading.paragraphs(doc[0], set()) == expected
    notes = [
        (b["trace"]["original"][slice(*s["source"])], pg.text[slice(*s["output"])])
        for b in pg.blocks
        for s in b["trace"]["spans"]
        if s["rule"] == "note-marker"
    ]
    assert notes == [("\x04", "¹")]


@pytest.mark.parametrize(
    "base, size, digit, expected",
    [
        ("10", 16, "4", "10⁴"),
        ("x", 20, "2", "x²"),
        ("about 10", 11, "4", "about 10⁴"),
        ("cm", 11, "2", "cm²"),
    ],
)
@pytest.mark.parametrize("after", [True, False])
def test_damaged_power_belongs_to_the_base_even_when_painted_later(base, size, digit, expected, after):
    raw = _word_note(base, "people changed", digit, base_size=size, after=after)
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert pg.text == expected + " people changed"
    events = [s for b in pg.blocks for s in b["trace"]["spans"]]
    assert not any(s["rule"] == "note-marker" for s in events)
    assert [pg.text[slice(*s["output"])] for s in events if s["rule"] == "superscript"] == [expected[-1]]


@pytest.mark.parametrize("angle", [0.02, 0.5])
def test_slight_tilt_does_not_disable_existing_bell_cleanup(angle):
    raw = _tilted(angle)
    pg = extract(raw, profile="reading", trace=True).pages[0]
    assert "\x07" in pg.raw_text
    assert pg.text == "Is this right" and not pg.warnings


def test_bundle_and_cache_keep_the_marker_and_expression_independently_addressable(tmp_path):
    data = _pdf()
    source = tmp_path / "note.pdf"
    source.write_bytes(data)
    out, cache = tmp_path / "bundle", tmp_path / "cache"
    assert (
        main(
            [
                str(source),
                "--profile",
                "reading",
                "--trace",
                "--cache-dir",
                str(cache),
                "--format",
                "bundle",
                "-o",
                str(out),
            ]
        )
        == 0
    )
    record = json.loads((out / "document.json").read_bytes())
    doc = Document.from_dict(record)
    assert doc == extract(data, profile="reading", trace=True, cache_dir=cache)
    assert (out / "body.txt").read_bytes() == "¹ α^{2} > 0 and prose.\n\f".encode()
    pg = doc.pages[0]
    assert (record["pages"][0]["start_line"], record["pages"][0]["end_line"]) == (1, 1)
    (block,) = iter_blocks(doc)
    assert block.raw_text == pg.raw_text and "\x04" in block.raw_text
    assert block.text == pg.text and block.source.page == 1
    assert source.read_bytes() == data


def test_standalone_three_module_reader_matches_note_positions(tmp_path, monkeypatch):
    folder = tmp_path / "note_reader"
    folder.mkdir()
    for name in ("paper_math.py", "formula_layout.py", "reading_order.py"):
        shutil.copyfile(Path(reading_order.__file__).with_name(name), folder / name)
    with pdf.open(stream=_pdf(), filetype="pdf") as doc:
        page = doc[0]
        rows = list(reading.lines(page, set()))
        monkeypatch.syspath_prepend(str(tmp_path))
        for name in list(sys.modules) + ["paperextract_accel"]:
            if name.split(".")[0] in ("paperextract", "paperextract_accel"):
                monkeypatch.setitem(sys.modules, name, None)
        order = importlib.import_module("note_reader.reading_order")
        layout = importlib.import_module("note_reader.formula_layout")

        def restore(page, rows, em):
            return layout.reconstruct(page, rows, em, display_rows=lambda ordered: ())

        groups = []
        assert order.assemble_paragraphs(page, rows, groups, {}, restore) == "¹ α^{2} > 0 and prose."
        ((line,),) = groups
        assert line.text[2:7] == "α^{2}" and line.ranges == ((2, 7),)


@pytest.mark.parametrize("prefix", ["The word", ""])
@pytest.mark.parametrize("x", [45.5, 46.4])
def test_inferred_space_before_inline_math_keeps_superscript(prefix, x):
    raw = _pdf(prefix=prefix, x=x, rise=5)
    expected = (f"{prefix}¹ " if prefix else "¹ ") + "α^{2} > 0 and prose."
    with pdf.open(stream=raw, filetype="pdf") as doc:
        assert reading.paragraphs(doc[0], set(), []) == expected
    traced = extract(raw, profile="reading", trace=True).pages[0]
    plain = extract(raw, profile="reading", trace=False).pages[0]
    assert traced.text == plain.text == expected
    assert not traced.warnings and not plain.warnings


def test_trace_preserves_attached_marker_when_splitting_same_line():
    with pdf.open() as doc:
        page = doc.new_page()
        encoded = "\x04".encode("utf-16-be").hex().encode("ascii")

        def mark_at(x, y, digit):
            page.insert_text((x, y), digit, fontsize=6)
            ref = page.get_contents()[-1]
            doc.update_stream(
                ref, b"/Span << /ActualText <FEFF" + encoded + b"> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC"
            )

        w = pdf.get_text_length("bar foo")
        mark_at(44 + w, 96, "2")
        page.insert_text((44 + w + 5, 100), "people changed")
        mark_at(40, 96, "1")
        page.insert_text((44, 100), "bar foo ")
        raw = doc.tobytes()

    traced = extract(raw, profile="reading", trace=True).pages[0]
    plain = extract(raw, profile="reading", trace=False).pages[0]
    assert traced.text == plain.text == "¹ bar foo² people changed"
    assert not traced.warnings and not plain.warnings
    rules = {span["rule"] for block in traced.blocks for span in block["trace"]["spans"]}
    assert "note-marker" in rules and "paragraph-join" not in rules


def test_reverse_paint_order_keeps_attached_note_after_rebuilt_inline_math():
    with pdf.open() as doc:
        page = doc.new_page()
        encoded = "\x04".encode("utf-16-be").hex().encode("ascii")

        def mark_at(x, y, digit):
            page.insert_text((x, y), digit, fontsize=6)
            ref = page.get_contents()[-1]
            doc.update_stream(
                ref, b"/Span << /ActualText <FEFF" + encoded + b"> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC"
            )

        tail_x = 45.5 + 15
        tail_w = pdf.get_text_length(" > 0 and foo")
        mark_at(tail_x + tail_w, 95, "2")
        page.insert_text((tail_x + tail_w + 5, 100), "people changed")
        mark_at(40, 95, "1")
        page.insert_text((45.5, 100), "α", fontname="japan")
        page.insert_text((45.5 + 11, 96), "2", fontsize=7)
        page.insert_text((tail_x, 100), " > 0 and foo ")
        raw = doc.tobytes()

    traced = extract(raw, profile="reading", trace=True).pages[0]
    plain = extract(raw, profile="reading", trace=False).pages[0]
    assert traced.text == plain.text == "¹ α^{2} > 0 and foo² people changed"
    assert not traced.warnings and not plain.warnings
    rules = {span["rule"] for block in traced.blocks for span in block["trace"]["spans"]}
    assert {"note-marker", "math-range"} <= rules and "paragraph-join" not in rules


@pytest.mark.parametrize(
    ("lead", "raised", "after", "bad"),
    [
        ("about 10", "4", " people", "104"),
        ("people", "1,2", " changed", "people1,2"),
        ("about 10", "-4", " people", "10-4"),
        ("about 10", "4,", " people", "104,"),
    ],
)
def test_prose_with_unflagged_raised_digit_keeps_warning_instead_of_flattening(lead, raised, after, bad):
    with pdf.open() as doc:
        page = doc.new_page()
        encoded = "\x04".encode("utf-16-be").hex().encode("ascii")
        page.insert_text((40, 95), "1", fontsize=6)
        ref = page.get_contents()[-1]
        doc.update_stream(
            ref, b"/Span << /ActualText <FEFF" + encoded + b"> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC"
        )
        page.insert_text((45.5, 100), lead)
        w = pdf.get_text_length(lead)
        page.insert_text((45.5 + w, 96), raised, fontsize=7)
        rw = pdf.get_text_length(raised, fontsize=7)
        page.insert_text((45.5 + w + rw + 1, 100), after)
        raw = doc.tobytes()

    res = extract(raw, profile="reading").pages[0]
    assert bad not in res.text or res.warnings


def test_mixed_math_and_unflagged_prose_superscript_keeps_warning():
    encoded = "\x04".encode("utf-16-be").hex().encode("ascii")
    # Case A: α² > 0 and about 10⁴ people
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 95), "1", fontsize=6)
        ref = page.get_contents()[-1]
        doc.update_stream(
            ref, b"/Span << /ActualText <FEFF" + encoded + b"> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC"
        )
        page.insert_text((45.5, 100), "α", fontname="japan")
        page.insert_text((56.5, 96), "2", fontsize=7)
        page.insert_text((60.5, 100), " > 0 and about 10")
        w = pdf.get_text_length(" > 0 and about 10")
        page.insert_text((60.5 + w, 96), "4", fontsize=7)
        page.insert_text((60.5 + w + 5, 100), " people")
        raw_a = doc.tobytes()
    res_a = extract(raw_a, profile="reading").pages[0]
    assert "104" not in res_a.text or res_a.warnings

    # Case B: about 10⁴ and α > 0
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 95), "1", fontsize=6)
        ref = page.get_contents()[-1]
        doc.update_stream(
            ref, b"/Span << /ActualText <FEFF" + encoded + b"> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC"
        )
        page.insert_text((45.5, 100), "about 10")
        w = pdf.get_text_length("about 10")
        page.insert_text((45.5 + w, 96), "4", fontsize=7)
        page.insert_text((45.5 + w + 5, 100), " and ")
        w2 = pdf.get_text_length(" and ")
        page.insert_text((45.5 + w + 5 + w2, 100), "α", fontname="japan")
        page.insert_text((45.5 + w + 16 + w2, 100), " > 0")
        raw_b = doc.tobytes()
    res_b = extract(raw_b, profile="reading").pages[0]
    assert "104" not in res_b.text or res_b.warnings


def test_line_never_attaches_leading_note_to_itself():
    with pdf.open() as doc:
        page = doc.new_page()
        encoded = "\x04".encode("utf-16-be").hex().encode("ascii")
        page.insert_text((100, 94), "9", fontsize=6)
        ref = page.get_contents()[-1]
        doc.update_stream(
            ref, b"/Span << /ActualText <FEFF" + encoded + b"> >> BDC\n" + doc.xref_stream(ref) + b"\nEMC"
        )
        page.insert_text((95, 100), ".", fontsize=16)
        page.insert_text((90, 100), "(", fontsize=11)
        page.insert_text((85, 100), ",", fontsize=11)
        raw = doc.tobytes()
    res = extract(raw, profile="reading").pages[0]
    assert "⁹" in res.text or res.warnings
