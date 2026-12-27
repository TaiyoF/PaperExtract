"""Keep each evidence block, its margin flag and its body text together."""

import pymupdf as pdf

from paperextract import engine, extract

STEM = "The test yielded p < 10"
RAISED = str.maketrans("-0123456789", "⁻⁰¹²³⁴⁵⁶⁷⁸⁹")


def power(page, y, exponent, stem=STEM):
    page.insert_text((45, y), stem, fontsize=11)
    page.insert_text((45 + pdf.get_text_length(stem, fontsize=11), y - 4), exponent, fontsize=7)


def paper(pages=3):
    """Raised powers in two body blocks, between recurring margin blocks."""
    with pdf.open() as doc:
        for n in range(pages):
            page = doc.new_page()
            page.insert_text((45, 30), "Journal of Synthetic Results")
            page.insert_text((45, 110), f"Opening paragraph {n + 1}.")
            power(page, 200, f"-{n + 4}")
            page.insert_text((45, 290), "A plain paragraph with 10-9 in ordinary type.")
            power(page, 380, f"-{n + 7}", "A second result gave p < 10")
            page.insert_text((45, 820), "Archive of recurring footers")
        return doc.tobytes()


def test_restored_text_stays_with_its_block_when_margins_are_dropped():
    result = extract(paper(), correct_symbols=False)
    for n, page in enumerate(result.pages):
        assert page.text.splitlines() == [
            f"Opening paragraph {n + 1}.",
            STEM + f"-{n + 4}".translate(RAISED),
            "A plain paragraph with 10-9 in ordinary type.",
            "A second result gave p < 10" + f"-{n + 7}".translate(RAISED),
        ]
        assert [b["margin"] for b in page.blocks] == [True, False, False, False, False, True]
        # The evidence keeps the source spelling, not the restored one.
        assert page.blocks[2]["text"] == f"{STEM}-{n + 4}\n"
        assert "⁻" not in page.raw_text + "".join(b["text"] for b in page.blocks)


def test_body_pairs_hold_the_page_blocks_themselves():
    with pdf.open(stream=paper(1), filetype="pdf") as doc:
        native = engine._native_page(doc[0], doc[0])
    assert len(native.page.blocks) == 6
    for (block, _), evidence in zip(native.body, native.page.blocks, strict=True):
        assert block is evidence
    changed = [i for i, (block, text) in enumerate(native.body) if text != block["text"]]
    assert changed == [2, 4]


def test_unchanged_body_text_is_not_stored_twice():
    """All pages stay pending until recurring margins are known."""
    with pdf.open(stream=paper(1), filetype="pdf") as doc:
        native = engine._native_page(doc[0], doc[0])
    # This block contains "10", so the superscript check rebuilds an equal string.
    block, text = native.body[3]
    assert "10-9" in text and text is block["text"]


def test_reordered_evidence_does_not_move_a_restored_exponent(monkeypatch):
    """Looking the text up by list position would print 10⁻⁴ in another paragraph."""
    data = paper()
    expected = [page.text for page in extract(data, correct_symbols=False).pages]
    original = engine._native_page

    def reordered(page, source):
        native = original(page, source)
        blocks = native[0].blocks
        blocks.append(blocks.pop(0))
        return native

    monkeypatch.setattr(engine, "_native_page", reordered)
    assert [page.text for page in extract(data, correct_symbols=False).pages] == expected
