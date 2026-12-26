import pymupdf as pdf
import pytest

from paperextract import extract
from paperextract.companions import attach

TITLE = "Field observations on perception and recall"
DOI = "10.5555/local-test.2026"
FIRST = "We measured response times in the laboratory with the same procedure in all conditions."
SECOND = "All participants repeated the task before leaving the laboratory and recorded their answers."


def paper():
    with pdf.open() as doc:
        pg = doc.new_page()
        for y, text in enumerate([TITLE, "doi: " + DOI, FIRST, SECOND, "X = 4            (1)"], 1):
            pg.insert_text((28, 95 + y * 34), text, fontsize=9)
        return doc.tobytes()


def xml(doi=DOI, text=FIRST):
    return f"""<article xmlns:mml="http://www.w3.org/1998/Math/MathML">
<front><article-meta><article-id pub-id-type="doi">{doi}</article-id>
<title-group><article-title>{TITLE}</article-title></title-group></article-meta></front>
<body><sec><title>Procedure</title><p>{text}</p><p>{SECOND}</p>
<disp-formula><label>(1)</label><mml:math><mml:mi>X</mml:mi><mml:mo>=</mml:mo>
<mml:mn>4</mml:mn><script>bad()</script></mml:math></disp-formula>
</sec></body><sub-article><body><p>ignore peer reports</p></body></sub-article></article>"""


def test_companion_does_not_contaminate_text_or_cache(tmp_path):
    f = tmp_path / "source.xml"
    f.write_text(xml(), encoding="utf8")
    raw = paper()
    base = extract(raw, cache_dir=tmp_path / "cache")
    checked = extract(raw, cache_dir=tmp_path / "cache", companions=[f, f])
    assert base.text == checked.text and base.text_sha256 == checked.text_sha256
    assert len(checked.references) == 1 and checked.references[0]["matched_paragraphs"] == 2
    assert checked.pages[0].supplements[0]["heading"] == "Procedure"
    assert extract(raw, cache_dir=tmp_path / "cache").references == []
    assert f.name not in checked.markdown
    f.write_text(xml(doi="10.5555/different"), encoding="utf8")
    with pytest.raises(ValueError, match="DOI"):
        extract(raw, companions=f, cache_dir=tmp_path / "cache")
    f.write_text(xml(text="Another version with unrelated results. " * 40), encoding="utf8")
    with pytest.raises(ValueError, match="agreement"):
        extract(raw, companions=f)


def test_mathml_uses_unique_equation_numbers_and_keeps_ocr_separate(tmp_path):
    f = tmp_path / "article.xml"
    f.write_text(xml(), encoding="utf8")
    doc = extract(paper())
    doc.pages[0].formulas = [{"label": "1", "tex": "X=3", "verified": False}]
    attach(doc, f)
    item = next(v for v in doc.pages[0].supplements if v["kind"] == "formula")
    assert "script" not in item["mathml"] and "bad()" not in item["mathml"]
    assert item["verified"] is False
    assert item["differences"] == ["numbers"]
    assert "companion-symbol-difference" in doc.pages[0].warnings
    assert doc.pages[0].formulas[0]["tex"] == "X=3"
    doc = extract(paper())
    doc.pages[0].formulas = [{"label": "1"}, {"label": "1"}]
    attach(doc, f)
    assert not any(v["kind"] == "formula" for v in doc.pages[0].supplements)


@pytest.mark.parametrize(
    ("one", "two", "kind"),
    [
        (r"\Delta \nu", r"\Delta v", "symbols"),
        (r"\sum x", r"\Sigma x", "symbols"),
        ("x_i", "x^i", "structure"),
        ("x^2+y", "x+y^2", "order"),
        ("x=10", "x=100", "numbers"),
        (r"\hat c", r"\tilde c", "accents"),
        (r"\sqrt{x}", "x", "structure"),
        ("x+y", "y+x", "symbols"),
    ],
)
def test_math_difference_signals(one, two, kind):
    from paperextract.mathcheck import differences

    assert kind in differences(one, {"tex": two})
    assert differences(one, {"tex": one}) == []
    assert differences("", {"tex": two}) == []


def test_auto_scan_selects_language_on_each_page():
    pytest.importorskip("winrt.windows.media.ocr")
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    if any(OcrEngine.try_create_from_language(Language(tag)) is None for tag in ("ja", "en-US")):
        pytest.skip("Need both offline OCR language packs")
    with pdf.open() as doc:
        for text, font in [
            ("実験群の参加者は合計で百二十名でした。", "japan"),
            ("The treatment group included 120 participants.", "helv"),
        ]:
            with pdf.open() as source:
                pg = source.new_page(width=550, height=300)
                for i in range(4):
                    pg.insert_text((30, 50 + i * 50), text, fontsize=18, fontname=font)
                dst = doc.new_page(width=550, height=300)
                dst.insert_image(dst.rect, pixmap=pg.get_pixmap(matrix=pdf.Matrix(2.8, 2.8)))
        pages = extract(doc.tobytes(), scan_ocr="auto").pages
    assert [p.scan["language"] for p in pages] == ["ja", "en-US"]
    assert "参加者" in pages[0].text and "120 participants" in pages[1].text
    assert all(p.text.startswith("〔OCR・原本未照合〕") and not p.scan["verified"] for p in pages)


def test_ocr_right_angle_rotations_return_to_source_space():
    pytest.importorskip("winrt.windows.media.ocr")
    from winrt.windows.globalization import Language
    from winrt.windows.media.ocr import OcrEngine

    if OcrEngine.try_create_from_language(Language("en-US")) is None:
        pytest.skip("English OCR pack not installed")
    turns = [0, 90, 180, 270]
    with pdf.open() as source, pdf.open() as doc:
        plain = source.new_page(width=550, height=300)
        for i in range(5):
            plain.insert_text(
                (30, 45 + i * 50), "The treatment group included 120 participants.", fontsize=18
            )
        pix = plain.get_pixmap(matrix=pdf.Matrix(2.5, 2.5))
        for turn in turns:
            vertical = turn % 180 != 0
            pg = doc.new_page(width=300 if vertical else 550, height=550 if vertical else 300)
            pg.insert_image(pg.rect, pixmap=pix, rotate=turn)
        result = extract(doc.tobytes(), scan_ocr="auto")
    for turn, page in zip(turns, result.pages, strict=True):
        assert page.scan and page.scan["verified"] is False
        assert page.text.count("120 participants") == 5
        bounds = pdf.Rect(0, 0, page.width, page.height)
        for entry in page.scan["lines"]:
            box = pdf.Rect(entry["bbox"])
            assert bounds.contains(box)
            assert (box.height > box.width) == bool(turn % 180)
            # Check the five physical baselines, independent of the OCR engine's own rotation.
            center = (box.x0 + box.x1) / 2 if turn % 180 else (box.y0 + box.y1) / 2
            if turn in (180, 270):
                center = 300 - center
            assert min(abs(center - (40 + i * 50)) for i in range(5)) < 7


def test_explicit_html_and_latex_are_inert_and_must_match(tmp_path):
    html = tmp_path / "paper.html"
    html.write_text(
        f'<html><head><meta name="citation_doi" content="{DOI}"></head>'
        f"<body><h1>{TITLE}</h1><h2>Overview</h2><p>{FIRST}</p><p>{SECOND}</p>"
        '<script>throw 42;</script><iframe src="http://invalid.example"></iframe></body></html>',
        encoding="utf8",
    )
    tex = tmp_path / "paper.tex"
    tex.write_text(
        r"\title{"
        + TITLE
        + r"}\doi{"
        + DOI
        + r"}\begin{document}\section{Methods}"
        + FIRST
        + "\n\n"
        + SECOND
        + r"\input{other}\begin{equation}X=4\tag{1}\end{equation}\end{document}",
        encoding="utf8",
    )
    doc = extract(paper(), companions=[html, tex])
    assert [r["format"] for r in doc.references] == ["html", "latex"]
    assert [r["heading"] for r in doc.pages[0].supplements] == ["Overview", "Methods"]
    assert "throw" not in doc.markdown
    assert not (tmp_path / "other").exists()


def test_external_entities_are_rejected(tmp_path):
    f = tmp_path / "malicious.xml"
    f.write_text(
        '<!DOCTYPE article [<!ENTITY note SYSTEM "file:///not-a-file">]><article><body><p>&note;</p></body></article>',
        encoding="utf8",
    )
    with pytest.raises(ValueError):
        extract(paper(), companions=[f])


def test_japanese_columns_and_prose_endings():
    with pdf.open() as doc:
        page = doc.new_page()
        for x, y, label in [
            (65, 50, "三番目の列です"),
            (320, 50, "一番目の列です"),
            (150, 50, "二番目の列です"),
        ]:
            page.insert_text((x, y), label, rotate=270, fontname="japan")
        first = extract(doc.tobytes()).pages[0]
    assert first.method == "vertical"
    assert first.text.splitlines() == ["一番目の列です", "二番目の列です", "三番目の列です"]
    with pdf.open() as doc:
        page = doc.new_page()
        lines = [
            "ことばが途中で切れてしまう文",
            "章を次の行から続けて読む文書",
            "でも段落の最後を区別します。",
            "段落が変わりました。",
        ]
        for i, s in enumerate(lines):
            page.insert_text((55, 100 + i * 17), s, fontsize=10, fontname="japan")
        item = extract(doc.tobytes()).pages[0]
    assert "文章を" in item.text
    assert "ます。\n\n段落" in item.text


def test_scan_ocr_is_explicit_and_does_not_replace_native_text():
    pytest.importorskip("winrt.windows.media.ocr")
    with pdf.open() as image:
        page = image.new_page(width=520, height=200)
        for i in range(3):
            page.insert_text((30, 45 + i * 45), "Participants made a decision every day.", fontsize=19)
        png = page.get_pixmap(matrix=pdf.Matrix(2, 2)).tobytes()
    with pdf.open() as doc:
        for i in range(2):
            pg = doc.new_page(width=520, height=200)
            pg.insert_image(pg.rect, stream=png)
            if i:
                pg.insert_text((10, 10), "This is native text")
        data = doc.tobytes()
    ordinary = extract(data)
    assert not ordinary.pages[0].text and not ordinary.pages[0].scan
    got = extract(data, scan_ocr="en")
    page = got.pages[0]
    assert page.scan["verified"] is False and "decision" in page.text
    assert not page.raw_text and "scan-ocr-unverified" in page.warnings
    assert got.pages[1].text == ordinary.pages[1].text and not got.pages[1].scan


def test_identity_is_not_a_prefix_and_exponents_are_not_concatenated(tmp_path):
    from paperextract.companions import _row, read_companion

    f = tmp_path / "other.xml"
    f.write_text(xml(doi=DOI[:-1]), encoding="utf8")
    with pytest.raises(ValueError, match="DOI"):
        extract(paper(), companions=f)
    for suffix in [".html", ".xml"]:
        table = "<table><tbody><tr><td>sample size</td><td>10<sup>2</sup></td></tr></tbody></table>"
        data = (
            xml().replace("</sec>", "<table-wrap>" + table + "</table-wrap></sec>")
            if suffix == ".xml"
            else table
        )
        src = tmp_path / ("numbers" + suffix)
        src.write_text(data, encoding="utf8")
        row = read_companion(src)[0].tables[0]["rows"][0]
        assert row[1] == "10²"
        assert _row(row) != _row(["sample size", "102"])
        assert _row(["p", "10⁻⁴"]) != _row(["p", "10−4"])
        assert _row(["p", "10⁻⁴"]) == _row(["p", "10⁻⁴"])


def test_malformed_and_nonmatching_companions_are_not_used(tmp_path):
    p = tmp_path / "bad.xml"
    p.write_text("<article>", encoding="utf8")
    with pytest.raises(ValueError):
        extract(paper(), companions=p)
    p.write_text(xml().replace(TITLE, "A different version with a different title"), encoding="utf8")
    with pytest.raises(ValueError, match="title"):
        extract(paper(), companions=p)


def test_doi_from_bibliography_or_later_page_cannot_authorize_attachment(tmp_path):
    f = tmp_path / "companion.xml"
    for title in ("", TITLE):
        f.write_text(xml(doi="10.5555/other").replace(TITLE, title), encoding="utf8")
        for prefix in ("References", "5. References", "引用文献", "Bibliography", ""):
            doc = extract(paper())
            doc.pages[0].raw_text += f"\n{prefix}\nSmith 10.5555/other"
            with pytest.raises(ValueError, match="DOI"):
                attach(doc, f)
            assert not doc.references and not doc.pages[0].supplements
    f.write_text(xml().replace(TITLE, TITLE + " in a different population"), encoding="utf8")
    with pytest.raises(ValueError, match="title"):
        extract(paper(), companions=f)


def test_significance_markers_are_preserved_in_companion_cells():
    from paperextract.companions import _row

    assert _row(["rate", "0.20**"]) != _row(["rate", "0.20"])


def test_table_discrepancy_has_location_without_rewriting_text(tmp_path):
    path = tmp_path / "paired.xml"
    data = xml().replace(
        "</sec>",
        """<table-wrap><label>Table 1</label><table><thead><tr>
                       <th>Condition</th><th>estimate</th></tr></thead><tbody>
                       <tr><td>Control</td><td>120</td></tr><tr><td>Experimental</td><td>90</td></tr>
                       <tr><td>Overall</td><td>10<sup>2</sup></td></tr></tbody></table></table-wrap></sec>""",
    )
    path.write_text(data, encoding="utf8")
    doc = extract(paper())
    doc.pages[0].tables = [{"rows": [["Control", "120"], ["Experimental", "90"], ["Overall", "102"]]}]
    original = doc.text
    attach(doc, path)
    item = next(v for v in doc.pages[0].supplements if v["kind"] == "table")
    assert item["check_rows"] == [2] and item["matched_rows"] == [0, 1] and item["table"] == 0
    assert doc.text == original
