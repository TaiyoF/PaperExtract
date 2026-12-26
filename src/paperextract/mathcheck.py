"""Flag observable differences; never assert mathematical equivalence."""

import re
import unicodedata

_COMMANDS = dict(
    zip(
        [
            "alpha",
            "beta",
            "gamma",
            "delta",
            "epsilon",
            "zeta",
            "eta",
            "theta",
            "iota",
            "kappa",
            "lambda",
            "mu",
            "nu",
            "xi",
            "omicron",
            "pi",
            "rho",
            "sigma",
            "tau",
            "upsilon",
            "phi",
            "chi",
            "psi",
            "omega",
            "Gamma",
            "Delta",
            "Theta",
            "Lambda",
            "Xi",
            "Pi",
            "Sigma",
            "Upsilon",
            "Phi",
            "Psi",
            "Omega",
        ],
        "αβγδεζηθικλμνξοπρστυφχψωΓΔΘΛΞΠΣΥΦΨΩ",
        strict=True,
    )
)
_COMMANDS.update(
    sum="∑",
    prod="∏",
    int="∫",
    sim="∼",
    neg="¬",
    lnot="¬",
    infty="∞",
    pm="±",
    mp="∓",
    cdot="·",
    times="×",
    div="÷",
    le="≤",
    ge="≥",
    leq="≤",
    geq="≥",
    ne="≠",
    neq="≠",
    approx="≈",
    equiv="≡",
    to="→",
    rightarrow="→",
    partial="∂",
    nabla="∇",
    varepsilon="ε",
    varphi="φ",
    frac="fraction",
    tfrac="fraction",
    dfrac="fraction",
    sqrt="radical",
)
_COMMANDS.update({v: v for v in ["log", "exp", "lim", "ln", "sin", "cos", "tan", "max", "min", "sign"]})
_TRANSLATE = str.maketrans("−–ϵϕ", "--εφ")
_SYMBOLS = re.compile(r"[A-Za-zα-ωΑ-Ω∑∏∫∼¬∞±∓·×÷≤≥≠≈≡→∂∇=+<>/-]")
_NUMBER = re.compile(r"\d+(?:\.\d+)?|\.\d+")


def _plain(s):
    return unicodedata.normalize("NFKC", s).translate(_TRANSLATE)


_ORDER = re.compile(_SYMBOLS.pattern + "|" + _NUMBER.pattern)


def _tex(text, label):
    text = re.sub(r"\\(?:tag\*?|label|begin|end)\s*\{[^{}]*\}", " ", text)
    if label:
        text = re.sub(r"\\(?:quad|qquad)\s*\(" + re.escape(label) + r"\)\s*$", "", text)
    names = re.findall(r"\\([a-zA-Z]+)", text)
    shapes = tuple(sum(_COMMANDS.get(n) == kind for n in names) for kind in ("fraction", "radical"))
    shapes += (len(re.findall(r"(?<!\\)_", text)), len(re.findall(r"(?<!\\)\^", text)))
    accents = [v.removeprefix("wide") for v in names if v in ("hat", "widehat", "tilde", "widetilde")]

    def translate(m):
        val = _COMMANDS.get(m[1], "")
        return " " if val in ("fraction", "radical") else val

    text = re.sub(r"\\([A-Za-z]+)", translate, text)
    text = _plain(text)
    return _NUMBER.findall(text), _SYMBOLS.findall(text), shapes, accents, _ORDER.findall(text)


def differences(ocr, source):
    """Keep order and multiplicity; layouts and OCR may still yield false alarms."""
    if not ocr:
        return []
    actual = _tex(ocr, source.get("label"))
    if xml := source.get("mathml"):
        # Strings are serialized from the allowlisted MathML tree. Joining
        # adjacent <mn>s would turn a fraction such as 1/2 into 12.
        symbols = _plain(source["symbols"])
        nums = [n for token in re.findall(r"<mn>([^<]*)</mn>", xml) for n in _NUMBER.findall(_plain(token))]
        paired = xml.count("<msubsup>") + xml.count("<munderover>")
        shapes = (
            xml.count("<mfrac>"),
            xml.count("<msqrt>"),
            paired + xml.count("<msub>") + xml.count("<munder>"),
            paired + xml.count("<msup>"),
        )
        accents = [
            "hat" if a in "^ˆ" else "tilde" for a in re.findall(r"<mo>([\^ˆ~˜∼])</mo>\s*</mover>", xml)
        ]
        # Preserve leaf boundaries when matching token order, including adjacent
        # numbers in a fraction, and decode entity-escaped inequalities.
        from html import unescape

        leaves = " ".join(unescape(t) for t in re.findall(r">([^<>]+)<", xml))
        expected = nums, _SYMBOLS.findall(symbols), shapes, accents, _ORDER.findall(_plain(leaves))
    elif text := source.get("tex"):
        expected = _tex(text, source.get("label"))
    else:
        return []
    reasons = [
        key
        for key, a, b in zip(
            ("numbers", "symbols", "structure", "accents"), actual[:4], expected[:4], strict=True
        )
        if a != b
    ]
    if not reasons and actual[4] != expected[4]:
        reasons.append("order")
    return reasons
