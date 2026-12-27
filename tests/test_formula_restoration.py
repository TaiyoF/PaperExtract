"""Pin how separately painted formulas rejoin prose, fractions and equation numbers."""

from types import SimpleNamespace

import pytest

from paperextract import _spatial, reading

EM = 10


def text(x, y, right, value, *, height=10, size=EM, **more):
    return reading.Line(x, y, right, y + height, value, size, 0, 0, **more)


def formula(x, y, right, value, **more):
    return text(x, y, right, value, math=True, **more)


class Page:
    """Only what the reader asks for. The counts show which page data was needed."""

    rect = SimpleNamespace(width=600)

    def __init__(self, *bars, chars=()):
        self.bars, self.chars = bars, chars
        self.drawings = self.characters = 0

    def get_cdrawings(self):
        self.drawings += 1
        return [{"rect": (x, y, right, y + 0.5)} for x, y, right in self.bars]

    def get_text(self, kind, flags):
        assert (kind, flags) == ("rawdict", reading.FLAGS)
        self.characters += 1
        spans = [{"chars": [{"c": c, "bbox": (x, 0, x + 10, 10)} for c, x in self.chars]}]
        return {"blocks": [{"number": 0, "lines": [{"spans": spans}]}, {"number": 1}]}


def restore(page, *rows):
    return reading.restore_formulas(page, list(rows), EM)


def test_pages_without_formulas_are_returned_untouched():
    rows = [text(0, 0, 50, "plain words"), text(60, 0, 80, "(1)")]
    assert reading.restore_formulas(object(), rows, EM) is rows
    empty = []
    assert reading.restore_formulas(object(), empty, EM) is empty


def test_one_formula_needs_no_drawings_and_a_lone_symbol_is_left_alone():
    page = Page((0, 20, 30))
    symbol, equation = formula(0, 0, 30, "x"), formula(0, 0, 30, "x = 1")
    assert restore(page, symbol)[0] is symbol
    (display,) = restore(page, equation)
    assert display.equation and not display.standalone_fraction and display.text == "x = 1"
    assert page.drawings == page.characters == 0


def test_inline_formulas_and_trailing_text_follow_x_order():
    rows = [
        text(200, 0, 230, "holds"),
        formula(65, 0, 80, "x = y"),
        text(10, 0, 60, "the value"),
        text(81, 0, 84, ","),
        formula(83, 0, 99, "z"),
        text(100, 0, 110, "for"),
    ]
    far, line = restore(Page(), *rows)
    assert far is rows[0]
    assert line.text == "the value x = y , z for"
    assert line.expressions == ("x = y", "z")
    assert (line.x, line.right, line.math, line.equation) == (10, 110, True, False)


@pytest.mark.parametrize(("offset", "merged"), [(46, False), (45.75, True), (-46, False), (-45.75, True)])
def test_inline_formulas_must_share_the_open_band(offset, merged):
    # These sizes have exact binary values, so 46 lies on the 0.46 em limit itself.
    rows = [text(0, 0, 500, "variable", height=100), formula(510, offset, 600, "x", height=100)]
    out = reading.restore_formulas(Page(), rows, 100)
    assert [l.text for l in out] == (["variable x"] if merged else ["variable", "x"])
    assert merged or all(a is b for a, b in zip(out, rows, strict=True))


def test_only_small_raised_digits_become_superscripts():
    host, variable = text(10, 0, 60, "variable"), formula(61, 0, 70, "x")
    raised = text(71, 0, 75, "2", height=8, size=7)
    assert restore(Page(), host, variable, raised)[0].text == "variable x ²"
    level = text(71, 0, 75, "2", height=10, size=7)
    assert restore(Page(), host, variable, level)[0].text == "variable x 2"
    large = text(71, 0, 75, "2", height=8, size=8)
    assert restore(Page(), host, variable, large)[0].text == "variable x 2"


def test_formula_inside_japanese_text_uses_character_positions():
    rows = [text(0, 0, 60, "値はです"), formula(21, 0, 38, "x"), formula(61, 0, 70, "y")]
    page = Page(chars=[("値", 0), ("は", 10), ("で", 40), ("す", 50)])
    (line,) = restore(page, *rows)
    assert line.text == "値はxですy"
    assert page.characters == 1


def test_inline_sum_takes_one_smaller_limit_below_it():
    host, total = text(10, 0, 60, "the sum"), formula(61, 0, 70, "∑")
    below = formula(62, 12, 66, "i", height=6, size=6)
    (line,) = restore(Page(), host, total, below)
    assert (line.text, line.expressions) == ("the sum ∑_i", ("∑_i",))
    # A full-size symbol is another formula, not a limit.
    big = formula(62, 12, 66, "i", height=6, size=9)
    assert [l.text for l in restore(Page(), host, total, big)] == ["the sum ∑", "i"]


def test_inline_fraction_consumes_its_denominator_once():
    host, top = text(10, 0, 60, "the ratio"), formula(61, 0, 81, "a+b")
    bottom = formula(61, 12, 81, "c")
    (line,) = restore(Page((61, 11, 81)), host, top, bottom)
    assert line.text == r"the ratio \frac{a+b}{c}"
    # An equation under a rule is not a denominator.
    equation = formula(61, 12, 81, "c = d")
    line, display = restore(Page((61, 11, 81)), host, top, equation)
    assert (line.text, display.text, display.equation) == ("the ratio a+b", "c = d", True)


def fraction(x, top="a", bottom="b", y=100):
    return formula(x, y - 12, x + 20, top), formula(x, y + 2, x + 20, bottom)


def test_inline_denominator_already_consumed_by_an_earlier_host():
    rows = [
        text(10, 12, 60, "lower line"),
        text(10, 0, 60, "upper line"),
        formula(61, 0, 81, "a+b"),
        formula(61, 12, 81, "c"),
    ]
    result = restore(Page((61, 11, 81)), *rows)
    assert [line.text for line in result] == ["lower line c", "upper line a+b"]


@pytest.mark.parametrize("x,y", [(100, 17), (160, 0)])
def test_gap_interrupts_an_equation_stack(x, y):
    result = restore(Page(), formula(100, 0, 130, "x = y"), formula(x, y, x + 30, "u = v"))
    assert [line.text for line in result] == ["x = y", "u = v"]


def test_off_axis_result_is_not_part_of_the_fraction():
    result = restore(Page((100, 30, 120)), *fraction(100, y=30), text(122, 31, 150, "= 3"))
    assert [line.text for line in result] == [r"\frac{a}{b}", "= 3"]


def test_nonfinite_baseline_preserves_the_ordered_display_scan():
    # A NaN interrupts the sorted run. Keep the subsequent symbol in this display.
    rows = [
        reading.Line(x, y, right, bottom, value, 6, 0, i, math=True)
        for i, (x, y, right, bottom, value) in enumerate(
            [(92, 104, 152, 110, "x = y"), (112, float("nan"), 152, 115, "x"), (151, 98, 191, 103, "n")]
        )
    ]
    assert [line.text for line in reading.restore_formulas(Page(), rows, 9)] == ["x = y x n"]


def test_standalone_fraction_and_the_same_pair_with_its_left_hand_side():
    (alone,) = restore(Page((100, 100, 120)), *fraction(100))
    assert alone.text == r"\frac{a}{b}"
    assert alone.standalone_fraction and not alone.printed
    (display,) = restore(Page((100, 100, 120)), *fraction(100), text(70, 95, 96, "f(x) ="))
    assert display.text == r"f(x) = \frac{a}{b}"
    assert not display.standalone_fraction and not display.printed
    # Prose at the same height does not belong to the fraction.
    words = text(60, 95, 96, "ratio =")
    assert restore(Page((100, 100, 120)), *fraction(100), words)[1] is words


def test_equation_number_marks_a_printed_fraction():
    (display,) = restore(Page((100, 100, 120)), *fraction(100), text(300, 95, 314, "（2.1）"))
    assert display.text == r"\frac{a}{b} （2.1）"
    assert (display.printed, display.standalone_fraction) == (False, True)
    assert (display.equation_tag, display.x, display.right) == ("2.1", 100, 314)
    # 42% of the page width is the furthest a number may be.
    far = text(372, 95, 386, "(2)")
    assert restore(Page((100, 100, 120)), *fraction(100), far)[1] is far


def test_result_supplies_a_number_unless_one_is_printed_beside_it():
    result = text(122, 95, 170, "= 3.5 (4)")
    (display,) = restore(Page((100, 100, 120)), *fraction(100), result)
    assert (display.text, display.equation_tag) == (r"\frac{a}{b} = 3.5 (4)", "4")
    (display,) = restore(Page((100, 100, 120)), *fraction(100), result, text(200, 95, 214, "(5)"))
    assert display.equation_tag == "5"
    words = text(122, 95, 170, "= about 3")
    display, left = restore(Page((100, 100, 120)), *fraction(100), words)
    assert left is words and display.equation_tag == ""


def test_shared_number_stays_with_the_last_expression_on_the_row():
    rows = [*fraction(100), text(122, 95, 140, "= 3"), formula(200, 95, 230, "x = y")]
    first, second = restore(Page((100, 100, 120)), *rows, text(260, 95, 274, "(1)"))
    assert first.text == r"\frac{a}{b} = 3"
    assert second.text == "x = y (1)"


@pytest.mark.parametrize(("height", "joined"), [(100, True), (103, False)])
def test_operator_links_rules_only_on_one_axis(height, joined):
    rows = [*fraction(100), text(122, 95, 130, "+"), *fraction(132, "c", "d", height)]
    out = restore(Page((100, 100, 120), (132, height, 152)), *rows)
    text_with_sign = r"\frac{a}{b} + \frac{c}{d}"
    assert (out[0].text == text_with_sign) == joined
    assert (out[0].standalone_fraction or out[0].printed) != joined


def test_split_denominator_is_joined_and_its_parts_disappear():
    top, digit = formula(120, 88, 128, "2"), formula(131, 102, 139, "4")
    (display,) = restore(Page((100, 100, 150)), top, digit, text(102, 102, 118, "3+"))
    assert display.text == r"\frac{2}{3+4}"
    assert display.joined_denominators == ((100, 150, 100, "3+4"),)


def test_display_limit_joins_its_sum_and_distant_symbols_stay():
    lone = formula(400, 100, 410, "q")
    late, total = formula(140, 100, 170, "x = y"), formula(110, 100, 132, "∑", height=12)
    limit = formula(123, 112, 128, "i", height=6, size=7)
    out = restore(Page(), late, lone, total, limit)
    assert [l.text for l in out] == ["∑_{i} x = y", "q"]
    assert out[1] is lone
    assert (out[0].x, out[0].right, out[0].bottom) == (110, 170, 118)
    # The same letter beside the sum is the next factor.
    beside = formula(133, 100, 138, "i", size=7)
    assert restore(Page(), late, total, beside)[0].text == "∑ i x = y"


def test_equal_lines_at_the_same_position_are_told_apart_by_value_and_identity():
    host = text(10, 0, 60, "variable")
    copies = [formula(61, 0, 80, "x") for _ in range(2)]
    # Both start beside the host. The search after a comma adds an equal line only once.
    assert restore(Page(), host, *copies)[0].expressions == ("x", "x")
    comma, after = text(76, 0, 79, ","), [formula(77, 0, 200, "y") for _ in range(2)]
    wide = [host, copies[0], comma, *after]
    out = restore(Page(), *wide)
    assert out[0].expressions == ("x", "y")
    assert out[1] is after[1]


@pytest.mark.parametrize("spacing", [11, 0])
@pytest.mark.parametrize("backend", ["python", "rust"])
def test_line_index_never_changes_the_result(monkeypatch, backend, spacing):
    make = _spatial.PythonRowIndex
    if backend == "rust":
        if _spatial.accelerator() is None:
            pytest.skip("install the optional accelerator to compare inline formulas")
        make = _spatial.accelerator().RowIndex
    rows = []
    for i in range(40):
        y = (i * 17 % 40) * spacing
        rows += [text(10 + i, y, 60, "variable"), formula(61, y, 84 + i, f"x_{i}")]
    monkeypatch.setattr(reading, "row_index", lambda rows: None)
    expected = restore(Page(), *rows)
    built = []

    def index(rows):
        built.append(len(rows))
        return make([(l.y + l.bottom) / 2 for l in rows])

    monkeypatch.setattr(reading, "row_index", index)
    assert restore(Page(), *rows) == expected
    assert built == [80]
    assert len(expected) == (40 if spacing else 1)
