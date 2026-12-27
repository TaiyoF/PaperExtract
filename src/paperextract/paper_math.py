"""Decode PDF math spans and combine positioned limits and fraction terms."""

import re
import unicodedata
from dataclasses import replace
from itertools import pairwise

CJK = re.compile(r"[\u3000-\u30ff\u3400-\u9fff\uf900-\ufaff\uff01-\uff60]")
SUPERSCRIPT = str.maketrans("0123456789", "⁰¹²³⁴⁵⁶⁷⁸⁹")

MATH_FONT = re.compile(
    r"STIX|Math|CMMI|CMSY|CMEX|MSBM|MSAM|LMMI|LMSY|EURM|EUSM|Symbol|MTExtra", re.IGNORECASE
)
INLINE_MATH_FONT = re.compile(
    r"^(?:CMMI|CMSY|CMEX|MSBM|MSAM|LMMI|LMSY|LMEX|EURM|EUSM|EUEX|STIX.*Math|CambriaMath|LatinModernMath|TeXGyre.*Math|MathematicalPi|MTExtra)",
    re.IGNORECASE,
)
INLINE_MATH_SYMBOL = re.compile(
    r"[∈∉⊂⊃⊆⊇∪∩→←↔⇔⇒≤≥≠±×÷∞∑∏∫∂∇∀∃∅⊥≡≈≃≅∝ΓΔΘΛΞΠΣΥΦΨΩα-ωµℂℍℕℙℚℝℤ\U0001D538-\U0001D550]"
)
BLACKBOARD = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "𝔸𝔹ℂ𝔻𝔼𝔽𝔾ℍ𝕀𝕁𝕂𝕃𝕄ℕ𝕆ℙℚℝ𝕊𝕋𝕌𝕍𝕎𝕏𝕐ℤ")
INLINE_MATH_BRIDGE = re.compile(r"^[0-9=+\-−*/:;,.\(\)\[\]\{\}|<>!′\'ΓΔΘΛΞΠΣΥΦΨΩ\s]+$")
INLINE_MATH_FUNC = re.compile(
    r"^(?:logit|log|ln|exp|sin|cos|tan|lim|sup|inf|max|min|arg|Pr|var|cov|corr|std|sgn|tr|rank|diag|det|dim|ker|hom|deg|gcd|mod|normal|binomial|exponential|poisson)$"
)
INLINE_MATH_SIGNAL = re.compile(
    r"[_^]\{|[=∈∉⊂⊃⊆⊇∪∩→←↔⇔⇒≤≥≠±×÷∞∑∏∫∂∇∀∃∅⊥≡≈≃≅∝<>|\\α-ωΑ-Ωµℂℍℕℙℚℝℤ\U0001D538-\U0001D550]|[A-Za-zµ]\("
)
CMEX_FONT = re.compile(r"(?:^|\+)CMEX\d+$", re.IGNORECASE)
CMEX_DISPLAY_GLYPHS = set("XYZ[\\]^_aI!") | {chr(c) for c in range(0x20)}
CMEX_TRANS = str.maketrans(
    {
        "P": "∑",
        "X": "∑",
        "Q": "∏",
        "Y": "∏",
        "R": "∫",
        "Z": "∫",
        "S": "⋃",
        "[": "⋃",
        "T": "⋂",
        "\\": "⋂",
        "]": "⨄",
        "^": "⋀",
        "_": "⋁",
        "a": "∐",
        "I": "∮",
        "p": "√",
        "q": "√",
        "r": "√",
    }
)
EQUATION_NO = re.compile(r"^[・. ]*[(（]\d+(?:\.\d+)*[)）]$")
OPERATOR = re.compile(r"[=∑∫≤≥∝≈≡∏⩾⩽]")
# Match the result itself, not a fixed physical width. Include scientific
# notation and the superscript digits emitted by some PDF text layers.
RESULT = re.compile(
    r"[=≈≃≅≤≥]\s*[+−-]?(?:\d+(?:[.,]\d+)?|[.,]\d+)(?:[eE][+−-]?\d+)?%?\s*[,.;]?(?:\s*\(\d+(?:\.\d+)*\))?$"
)

# Some subset Type1 fonts have glyph names like u1D466 but no ToUnicode map.
# The extracted character is the low 16 bits of the mathematical symbol.
TRUNCATED = re.compile("[\ud400-\ud7ff]")
NEW_TX = re.compile(r"(?:^|\+)NewTXMI(?:5|7)?$")


def _decode_cmex(text, has_bracket_pair=False):
    if has_bracket_pair and ("[" in text or "]" in text):
        out = text.translate({k: v for k, v in CMEX_TRANS.items() if k not in (ord("["), ord("]"))})
    else:
        out = text.translate(CMEX_TRANS)
    return re.sub(r"[\x00-\x1f]", "", out)


def math_text(spans):
    base = max(spans, key=lambda s: s["size"])
    has_bracket_pair = any("[" in s["text"] for s in spans) and any("]" in s["text"] for s in spans)
    result = []
    mode = ""
    for s in spans:
        t = _decode_cmex(s["text"], has_bracket_pair) if CMEX_FONT.search(s["font"]) else s["text"]
        marker = ""
        if t.strip() and s["size"] < base["size"] * 0.86:
            delta = s["origin"][1] - base["origin"][1]
            if s.get("flags", 0) & 1 or delta < -base["size"] * 0.12:
                marker = "^"
            elif delta > base["size"] * 0.12:
                marker = "_"
        if marker != mode:
            if mode:
                result.append("}")
            if marker:
                result.append(marker + "{")
            mode = marker
        result.append(t.strip() if mode else t)
    return "".join(result) + ("}" if mode else "")


def decode_math(font, text):
    if font.rsplit("+", 1)[-1] == "txexs":
        return text.translate(str.maketrans("\x1aÍÕÎÖpqr\x00\x01\x10\x11\x12\x13bcd", "⎧∑∑∏∏√√√()()()ˆˆˆ"))
    if not NEW_TX.search(font):
        return text

    def restore(m):
        symbol = chr(ord(m[0]) + 0x10000)
        if unicodedata.name(symbol, "").startswith("MATHEMATICAL "):
            return unicodedata.normalize("NFKC", symbol)
        return m[0]

    return TRUNCATED.sub(restore, text)


def tx_line(spans):
    """Recover inline math without matching single variables inside prose."""
    base = max(
        (s for s in spans if s["font"].rsplit("+", 1)[-1] != "txexs" and s["text"].strip()),
        key=lambda s: s["size"],
        default=spans[0],
    )
    size = max(base["size"], 0.01)
    text = ""
    ranges = []
    start = None
    script = ""
    script_size = script_y = 0
    nested = False
    for index, span in enumerate(spans):
        font = span["font"].rsplit("+", 1)[-1]
        raw = decode_math(font, span["text"])
        token = " ".join(raw.split())
        if not token:
            if text and not text.endswith(" "):
                text += " "
            continue
        delta = (span["origin"][1] - base["origin"][1]) / size
        small = span["size"] < 0.86 * size and font != "txexs"
        mode = ("_" if delta > 0.09 else "^" if delta < -0.14 else "") if small else ""
        inner = script and span["size"] < script_size * 0.85
        if inner:
            mode = script
        function = re.fullmatch(r"logit|log|exp|sin|cos|normal|binomial|exponential|poisson|Pr", token)
        math = (
            token in ("ˆ", "˜")
            or NEW_TX.search(font)
            or font.startswith(("txsy", "txmi", "txex"))
            or function
            and index + 1 < len(spans)
            and spans[index + 1]["text"].strip()[:1] in ("(", "−", "+", "|")
            or function
            and index + 1 < len(spans)
            and spans[index + 1]["size"] < 0.86 * size
            or start is not None
            and (mode or re.fullmatch(r"[\d.,()]+", token))
        )
        if script and (script != mode or not math):
            text = text.rstrip() + ("}}" if nested else "}")
            script = ""
            nested = False
        if start is not None and not math:
            ranges.append((start, len(text.rstrip())))
            start = None
            if (token[0].isalpha() or token.startswith("(")) and not text.endswith((" ", "(")):
                text += " "
        if (
            not mode
            and text
            and not text.endswith(" ")
            and (raw[0].isspace() or math and start is None and text[-1].isalnum() and token[0].isalnum())
        ):
            text += " "
        if math:
            if start is None:
                start = len(text)
            if mode and not script:
                if start == len(text):
                    start = len(text.rstrip())
                text = text.rstrip() + mode + "{"
                script = mode
                script_size = span["size"]
                script_y = span["origin"][1]
            elif inner and not nested:
                text += "_{" if span["origin"][1] > script_y else "^{"
                nested = True
            elif nested and span["size"] >= script_size * 0.85:
                text += "}"
                nested = False
        elif span["flags"] & 1:
            token = token.translate(SUPERSCRIPT)
        text += token
        if raw[-1].isspace():
            text += " "
    text = text.rstrip()
    if script:
        text += "}}" if nested else "}"
    if start is not None:
        ranges.append((start, len(text)))
    return text, tuple((a, b) for a, b in ranges if re.search(r"[a-zA-Zα-ωΑ-Ω∑∏∫]", text[a:b]))


def _trim_math_range(text, a, b):
    """Trim trailing sentence punctuation and unmatched outer delimiters from an inline math span."""
    while a < b and text[a].isspace():
        a += 1
    while b > a and text[b - 1] in " ,.;:":
        b -= 1
    # Trim unmatched leading open brackets or trailing close brackets.
    # Treat '(' and '[' as interchangeable for half-open intervals like [0, 1) and (0, T].
    opens, closes = {"(", "[", "{"}, {")", "]", "}"}

    def matches(op, cl):
        return (op == "{" and cl == "}") or (op in "([" and cl in ")]")

    changed = True
    while changed and a < b:
        changed = False
        sub = text[a:b]
        if sub[0] in opens:
            depth = 0
            matched = False
            for ch in sub:
                if ch == sub[0] or (sub[0] in "([" and ch in "(["):
                    depth += 1
                elif matches(sub[0], ch):
                    depth -= 1
                    if depth == 0:
                        matched = True
                        break
            if not matched:
                a += 1
                while a < b and text[a].isspace():
                    a += 1
                changed = True
                continue
        if sub[-1] in closes:
            depth = 0
            matched = False
            for ch in reversed(sub):
                if ch == sub[-1] or (sub[-1] in ")]" and ch in ")]"):
                    depth += 1
                elif matches(ch, sub[-1]):
                    depth -= 1
                    if depth == 0:
                        matched = True
                        break
            if not matched:
                b -= 1
                while b > a and text[b - 1] in " ,.;:":
                    b -= 1
                changed = True
    return a, b


def inline_math_line(spans, has_bracket_pair=False):
    """Recover inline TeX-style math (subscripts, superscripts, blackboard bold) from mixed prose lines."""
    non_cmex = [s for s in spans if s["text"].strip() and not CMEX_FONT.search(s["font"])]
    base = max(non_cmex, key=lambda s: s["size"], default=spans[0])
    size = max(base["size"], 0.01)
    parsed = []
    for s in spans:
        font = s["font"].rsplit("+", 1)[-1]
        raw = _decode_cmex(s["text"], has_bracket_pair) if CMEX_FONT.search(font) else s["text"]
        if font.upper().startswith("MSBM"):
            raw = raw.translate(BLACKBOARD)
        token = " ".join(raw.split())
        strict = bool(INLINE_MATH_FONT.search(font)) or (
            bool(token)
            and not CJK.search(token)
            and bool(INLINE_MATH_SYMBOL.search(token))
            and not re.search(r"[A-Za-z]{3,}", token)
        )
        parsed.append((s, font, raw, token, strict))

    def next_nonempty(idx):
        for j in range(idx + 1, len(parsed)):
            if parsed[j][3]:
                return parsed[j]
        return None

    text = ""
    ranges = []
    start = None
    script = ""
    script_size = script_y = 0
    nested = False
    has_strict_in_run = False
    for index, (span, font, raw, token, strict) in enumerate(parsed):
        if not token:
            if text and not text.endswith(" "):
                text += " "
            continue
        delta = (span["origin"][1] - base["origin"][1]) / size
        small = span["size"] < 0.86 * size and not CMEX_FONT.search(font)
        mode = (
            ("_" if delta > 0.09 else "^" if (delta < -0.14 or (span.get("flags", 0) & 1)) else "")
            if small
            else ""
        )
        inner = script and span["size"] < script_size * 0.85
        if inner:
            mode = script
        nxt = next_nonempty(index)
        is_func = bool(INLINE_MATH_FUNC.match(token)) and (
            nxt is not None
            and (nxt[4] or nxt[3][:1] in ("(", "[", "−", "+", "|") or nxt[0]["size"] < 0.86 * size)
        )
        is_open_lead = (
            start is None
            and not CJK.search(token)
            and bool(re.fullmatch(r"[\(\[\{]+", token))
            and nxt is not None
            and nxt[4]
        )
        is_trail_punct = bool(re.fullmatch(r"[.,;:]+", token)) and (
            nxt is None or (not nxt[4] and not INLINE_MATH_BRIDGE.match(nxt[3]))
        )
        is_bridge = (
            start is not None
            and not CJK.search(token)
            and not is_trail_punct
            and (bool(mode) or bool(INLINE_MATH_BRIDGE.match(token)) or is_func)
        )
        math = (strict and not is_trail_punct) or is_open_lead or is_bridge or (start is None and is_func)
        if script and (script != mode or not math):
            text = text.rstrip() + ("}}" if nested else "}")
            script = ""
            nested = False
        if start is not None and not math:
            if has_strict_in_run:
                ranges.append((start, len(text.rstrip())))
            start = None
            has_strict_in_run = False
            if (token[0].isalpha() or token.startswith("(")) and not text.endswith((" ", "(", "[", "{")):
                text += " "
        if (
            not mode
            and text
            and not text.endswith(" ")
            and (raw[0].isspace() or math and start is None and text[-1].isalnum() and token[0].isalnum())
        ):
            text += " "
        if math:
            if start is None:
                start = len(text)
                has_strict_in_run = False
            if strict or mode:
                has_strict_in_run = True
            if mode and not script and start < len(text.rstrip()):
                text = text.rstrip() + mode + "{"
                script = mode
                script_size = span["size"]
                script_y = span["origin"][1]
            elif inner and not nested:
                text += "_{" if span["origin"][1] > script_y else "^{"
                nested = True
            elif nested and span["size"] >= script_size * 0.85:
                text += "}"
                nested = False
        elif (span["flags"] & 1) and small:
            token = token.translate(SUPERSCRIPT)
        token = re.sub(r"/\s*∈", "∉", token)
        token = re.sub(r"\u0338\s*=", " ≠", token)
        if token.startswith("∈") and text.rstrip().endswith("/"):
            text = text.rstrip()[:-1]
            if start is not None and start > len(text):
                start = len(text)
            token = ("" if not text or text.endswith(" ") else " ") + "∉" + token[1:]
        elif token.startswith("=") and text.rstrip().endswith("\u0338"):
            text = text.rstrip()[:-1]
            if start is not None and start > len(text):
                start = len(text)
            token = ("" if not text or text.endswith(" ") else " ") + "≠" + token[1:]
        text += token
        if raw[-1].isspace():
            text += " "
    text = text.rstrip()
    if script:
        text += "}}" if nested else "}"
    if start is not None and has_strict_in_run:
        ranges.append((start, len(text)))
    cleaned = []
    for a, b in ranges:
        b = min(b, len(text))
        a, b = _trim_math_range(text, a, b)
        if b <= a:
            continue
        seg = text[a:b]
        if seg.startswith(("^{", "_{")):
            continue
        if INLINE_MATH_SIGNAL.search(seg) or re.fullmatch(r"[A-Za-z](?:\s*,\s*[A-Za-z])*", seg):
            cleaned.append((a, b))
    return text, tuple(cleaned)


def combine_limits(rows):
    # PyMuPDF may put the lower bound and rest of the same sentence in a new block.
    out = []
    for line in rows:
        if (
            out
            and line.text.startswith("_{")
            and re.search(r"[∑∏∫]\^{[^}]+}$", out[-1].text)
            and abs(line.x - out[-1].right) < line.size
            and abs(line.y - out[-1].y) < line.size
        ):
            prev = out.pop()
            n = len(prev.text)
            ranges = prev.ranges
            tail = line.ranges
            if ranges and tail and tail[0][0] == 0:
                ranges = ranges[:-1] + ((ranges[-1][0], n + tail[0][1]),)
                tail = tail[1:]
            line = replace(
                prev,
                text=prev.text + line.text,
                right=max(prev.right, line.right),
                bottom=max(prev.bottom, line.bottom),
                ranges=ranges + tuple((a + n, b + n) for a, b in tail),
            )
        out.append(line)
    return out


def fraction_text(top, bottom):
    # Prefixes such as "p(x|y) =" can share a span with the numerator.
    prefix, sep, numerator = top.rpartition("=")
    numerator = numerator.strip()
    if re.fullmatch(r"[A-Za-z]\([^()]*\)|\d+", numerator) and re.fullmatch(r"[A-Za-z]\([^()]*\)|\d+", bottom):
        return top + "/" + bottom
    return (prefix + sep + " " if sep else "") + r"\frac{" + numerator + "}{" + bottom.strip() + "}"


def denominator_parts(rows, used, top, den, left, right):
    """Collect simple operands painted in a text font on the denominator baseline."""
    parts = [den]
    center = (den.y + den.bottom) / 2
    for row in rows:
        if row is top or row is den or row.x >= right or row.right <= left:
            continue
        if not den.y < (row.y + row.bottom) / 2 < den.bottom:
            continue
        if (
            row.math
            or id(row) in used
            or row.x < left - 1
            or row.right > right + 1
            or abs(row.size - den.size) > 0.15 * den.size
            or abs((row.y + row.bottom) / 2 - center) > 0.2 * den.size
        ):
            return
        parts.append(row)
    if len(parts) == 1:
        return
    parts.sort(key=lambda row: row.x)
    if any(a.right > b.x + 0.5 for a, b in pairwise(parts)):
        return
    text = "".join(p.text.replace(" ", "") for p in parts)
    if re.fullmatch(r"(?:\d+(?:\.\d+)?|[A-Za-z])(?:[+−-](?:\d+(?:\.\d+)?|[A-Za-z]))+", text):
        return text, parts
