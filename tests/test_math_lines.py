"""Check inline math decoding span by span: scripts, nesting, spaces, ranges and font differences."""

import pytest

from paperextract.paper_math import inline_math_line, tx_line

TX = "ABCDEF+NewTXMI"


def span(text, font="Times-Roman", size=10, rise=0, flags=0):
    """A span whose baseline sits `rise` points above the line's baseline."""
    return {"text": text, "font": font, "size": size, "origin": (0, 100 - rise), "flags": flags}


def cm(text, size=10, rise=0, flags=0):
    return span(text, "CMMI10", size, rise, flags)


def tx(text, size=10, rise=0, flags=0):
    return span(text, TX, size, rise, flags)


def read(decoder, *spans):
    """Return the text and the marked substrings, checking that the ranges are ordered and in bounds."""
    text, ranges = decoder(list(spans))
    ends = [0, *(end for pair in ranges for end in pair), len(text)]
    assert ends == sorted(ends)
    return text, [text[a:b] for a, b in ranges]


# Both decoders open, nest and close scripts identically once a base precedes them.
@pytest.mark.parametrize(("decoder", "math"), [(tx_line, tx), (inline_math_line, cm)])
@pytest.mark.parametrize(
    ("scripts", "expected"),
    [
        ([("i", 7, -2)], "x_{i}"),
        ([("i", 7, 4)], "x^{i}"),
        ([("i", 7, -2), ("n", 7, 4)], "x_{i}^{n}"),
        ([("i", 7, -2), ("j", 5, -4)], "x_{i_{j}}"),
        ([("i", 7, -2), ("j", 5, 0)], "x_{i^{j}}"),
        ([("i", 7, 4), ("j", 5, 2)], "x^{i_{j}}"),
        # A return to the script size closes only the inner level; a second one can open again.
        ([("i", 7, -2), ("j", 5, -4), ("k", 7, -2)], "x_{i_{j}k}"),
        ([("i", 7, -2), ("j", 5, -4), ("k", 7, -2), ("l", 5, 0)], "x_{i_{j}k^{l}}"),
        # A third level stays inside the second.
        ([("i", 7, -2), ("j", 5, -4), ("k", 3, -6)], "x_{i_{jk}}"),
        # An inner limit is measured against the script, not against the main baseline.
        ([("i", 7, -2), ("j", 5, 4)], "x_{i^{j}}"),
        ([("i", 7, -2), ("j", 5, -4), ("n", 7, 4)], "x_{i_{j}}^{n}"),
        ([(" i ", 7, -2), (" j ", 5, -4)], "x_{i _{j}}"),
        # Equal baselines nest upward, and 0.85 of the script size already returns to it.
        ([("i", 7, -2), ("j", 5, -2)], "x_{i^{j}}"),
        ([("i", 7, -2), ("j", 5, -4), ("k", 7 * 0.85, -2)], "x_{i_{j}k}"),
    ],
)
def test_scripts_open_nest_and_close(decoder, math, scripts, expected):
    spans = [math("x"), *(math(*script) for script in scripts)]
    assert read(decoder, *spans) == (expected, [expected])
    assert read(decoder, span("If "), *spans, span(" holds")) == (f"If {expected} holds", [expected])
    # Prose that touches the script is separated from it, but is not part of the range.
    assert read(decoder, *spans, span("holds")) == (f"{expected} holds", [expected])


@pytest.mark.parametrize(("decoder", "math"), [(tx_line, tx), (inline_math_line, cm)])
def test_script_thresholds_are_strict(decoder, math):
    def marks(size, y):
        script = math("i", size) | {"origin": (0, y)}
        return read(decoder, math("x"), script)[0]

    assert marks(8.6, 102) == "xi" and marks(8.59, 102) == "x_{i}"
    assert marks(7, 100.89) == "xi" and marks(7, 100.91) == "x_{i}"
    assert marks(7, 98.61) == "xi" and marks(7, 98.59) == "x^{i}"
    # 0.85 of the script's own size separates a nested limit from more of the same script.
    assert read(decoder, math("x"), math("i", 8, -2), math("j", 6.8, -4))[0] == "x_{ij}"
    assert read(decoder, math("x"), math("i", 8, -2), math("j", 6.79, -4))[0] == "x_{i_{j}}"


@pytest.mark.parametrize(("decoder", "math"), [(tx_line, tx), (inline_math_line, cm)])
def test_a_closed_script_does_not_affect_later_ones(decoder, math):
    spans = [math("x"), math("i", 7, -2), span(" and "), math("y"), math("j", 5, -4)]
    assert read(decoder, *spans) == ("x_{i} and y_{j}", ["x_{i}", "y_{j}"])


@pytest.mark.parametrize(("decoder", "math"), [(tx_line, tx), (inline_math_line, cm)])
def test_blank_spans_and_edges_keep_single_spaces(decoder, math):
    spans = [span(" "), math("x"), span(" \u2009"), span("\t"), math("= y"), span("  ")]
    assert read(decoder, *spans) == ("x = y", ["x = y"])
    # A blank inside a script stays there; the closing brace moves in front of it.
    assert read(decoder, math("x"), math("i", 7, -2), span(" "), math("j", 7, -2)) == ("x_{i j}", ["x_{i j}"])
    assert read(decoder, math("x"), math("i", 7, -2), span(" "), span("so")) == ("x_{i} so", ["x_{i}"])
    assert decoder([span(" ")]) == ("", ())


def test_only_tx_lines_may_begin_a_range_with_a_script():
    # TX paints limits after an operator from another line, so the script itself starts the range.
    assert read(tx_line, span("sum "), tx("i", 7, -2), span(" of")) == ("sum_{i} of", ["_{i}"])
    assert read(inline_math_line, span("sum "), cm("i", 7, -2), cm(" = x"), span(" of")) == (
        "sum i = x of",
        ["i = x"],
    )


def test_bracket_endings_take_a_space_only_after_tx_math():
    for opener, joined in [("(", True), ("[", False), ("{", False)]:
        end = "" if joined else " "
        assert read(tx_line, tx("x" + opener), span("so"))[0] == f"x{opener}{end}so"
        assert read(inline_math_line, cm("x" + opener), span("so"))[0] == f"x{opener}so"


def test_raised_flag_only_marks_scripts_in_inline_lines():
    assert read(inline_math_line, cm("x"), cm("2", 7, 0, 1))[0] == "x^{2}"
    assert read(tx_line, tx("x"), tx("2", 7, 0, 1))[0] == "x2"
    # Raised prose digits become Unicode superscripts; inline lines also require the smaller size.
    assert read(tx_line, tx("x"), span(" so"), span("12", flags=1))[0] == "x so¹²"
    assert read(inline_math_line, cm("x"), span(" so"), span("12", flags=1))[0] == "x so12"
    assert read(inline_math_line, cm("x"), span(" so"), span("12", size=6, rise=4, flags=1))[0] == "x so¹²"


def test_tx_symbols_and_operators_keep_their_fonts_apart():
    # The truncated code point is restored only for NewTXMI; txexs maps its own byte values.
    assert read(tx_line, tx("\ud466"), span(" and "), span("\ud466")) == ("y and \ud466", ["y"])
    limits = [tx("\ud456", 7, -2), tx("\ud45b", 7, 4)]
    assert read(tx_line, span("the "), span("\u00cd", "txexs"), *limits, tx("\ud465")) == (
        "the ∑_{i}^{n}x",
        ["∑_{i}^{n}x"],
    )
    # A small txexs operator is never a script.
    assert read(tx_line, tx("x"), span("\u00cd", "txexs", 5, -4))[0] == "x∑"


def test_cmex_operators_take_limits_without_becoming_scripts():
    limits = [cm("i", 7, -2), cm("n", 7, 4)]
    assert read(inline_math_line, span("the "), span("P", "CMEX10"), *limits, cm(" x")) == (
        "the ∑_{i}^{n} x",
        ["∑_{i}^{n} x"],
    )
    assert read(inline_math_line, cm("x"), span("R", "CMEX7", 5, -4))[0] == "x∫"
    # A bracket pair elsewhere on the line keeps CMEX brackets from becoming set operators.
    assert inline_math_line([cm("x"), span("[", "CMEX10")], False)[0] == "x⋃"
    assert inline_math_line([cm("x"), span("[", "CMEX10")], True)[0] == "x["


def test_blackboard_letters_count_code_points_in_ranges():
    text, ranges = inline_math_line(
        [span("in "), span("AR", "MSBM10"), cm("n", 7, 4), span(" and "), cm("x")]
    )
    assert text == "in 𝔸ℝ^{n} and x"
    assert ranges == ((3, 9), (14, 15))
    # Without a blackboard font the letter is prose, so the exponent has no base to attach to.
    assert read(inline_math_line, span("in "), span("A", "Helvetica"), cm("n", 7, 4))[0] == "in An"


def test_separate_negation_strokes_move_the_range_start():
    assert read(inline_math_line, span("but "), cm("x /"), cm("∈ A")) == ("but x ∉ A", ["x ∉ A"])
    assert read(inline_math_line, span("so "), cm("a "), span("\u0338", "CMSY10"), span("= "), cm("b")) == (
        "so a ≠ b",
        ["a ≠ b"],
    )
    # The stroke itself opened the range, or belonged to prose or an open script.
    assert read(inline_math_line, span("but"), cm(" /"), cm("∈ A")) == ("but ∉ A", ["∉ A"])
    assert read(inline_math_line, span("and/"), cm("∈ A")) == ("and ∉ A", ["∉ A"])
    assert read(inline_math_line, span("and/ "), cm("∈ A")) == ("and ∉ A", ["∉ A"])
    assert read(inline_math_line, cm("x"), cm("i/", 7, -2), cm("∈ A", 7, -2)) == ("x_{i ∉ A}", ["x_{i ∉ A}"])


def test_ranges_need_math_evidence():
    # Japanese ends the script even when it is painted at the same size and height.
    note = span("の", "NotoSerifCJKjp", 7, -2)
    assert read(inline_math_line, cm("x"), cm("i", 7, -2), note) == ("x_{i} の", ["x_{i}"])
    # A bracketed single letter or a bare number leaves no range behind.
    assert read(inline_math_line, span("see "), span("("), cm("x"), span(")"), span(" now")) == (
        "see (x) now",
        [],
    )
    assert read(tx_line, tx("12"), span(" units")) == ("12 units", [])
    assert read(tx_line, span("see ("), tx("x"), span(" now")) == ("see (x now", ["x"])
    assert read(tx_line, span("log"), span("("), tx("p"), span(") "), span("so")) == ("log(p) so", ["log(p)"])
    assert read(inline_math_line, span("log"), cm("(p)"), span(" so")) == ("log(p) so", ["log(p)"])
    assert read(inline_math_line, span("log"), cm("p"), span(" so")) == ("logp so", [])
    # Functions of plain digits need a script or a math font somewhere in their own range.
    plain = [span("log"), span("(1)"), span(" is")]
    assert read(inline_math_line, *plain) == ("log(1) is", [])
    assert read(inline_math_line, cm("x = 1"), span(" so "), *plain) == ("x = 1 so log(1) is", ["x = 1"])
    assert read(inline_math_line, span("log"), span("2", size=7, rise=-2), span("(1)")) == (
        "log_{2}(1)",
        ["log_{2}(1)"],
    )


@pytest.mark.parametrize(("decoder", "math"), [(tx_line, tx), (inline_math_line, cm)])
def test_incomplete_spans_fail_on_the_missing_key(decoder, math):
    for key in ("text", "font", "size", "origin"):
        broken = math("i", 7, -2)
        del broken[key]
        with pytest.raises(KeyError, match=key):
            decoder([math("x"), broken])
    # Flags are read only for prose, so a math span may omit them.
    script, prose = math("i", 7, -2), span("so")
    del script["flags"], prose["flags"]
    assert decoder([math("x"), script])[0] == "x_{i}"
    with pytest.raises(KeyError, match="flags"):
        decoder([math("x"), prose])
    with pytest.raises(IndexError):
        decoder([])
