"""Repair verified embedded glyph mappings without touching a source file."""

import re
from collections import defaultdict
from hashlib import sha256
from io import BytesIO

from .winansi import SYMBOLS

# A font name or an isolated character is insufficient evidence for a correction.
# The first four entries were checked against printed glyphs and publisher XML.
_OUTLINES = {
    "comma": ("2c", "002c", "003c", "23fe3853f2e51be09c93eb4b683262f6414e864ffdcf03e7efd258f8ce1c6150"),
    "two": ("32", "0032", "2212", "3013296ac23f327dfcf7d6141fb9384b79feeeb55a5663995eb665ae6ba2033c"),
    "period": ("2e", "002e", "003e", "b8429ad80ae9c8c316378c48e69d8a72cde8655489201fe77f9e2856088e800a"),
    "five": ("35", "0035", "003d", "5e75abda713d7060a48ce00a8031b7ebb873c731549e80b0a1d70e881588f5bd"),
    "exclamdown": ("a1", "00a1", "00b1", "315f20408a986e1ee90ff27b0d9f5e2b79108a0301743840947c03c96eb947e1"),
    # B2MathRegularRoman. The printed χ² and |t| use private-use characters.
    "uniEA32": ("03", "ea32", "00b2", "ed29c07aa7f0d9c2571262cd2181d7a4bec679fe1deb86bfde680694f15d7c65"),
    "uniE60B": ("05", "e60b", "007c", "f466e8ed9e02f0803700d0dd4892445edd13fee993cb62154612c8b4023c431b"),
    "c02A0": ("3f", "003f", "201c", "7aea46b3a2b053adfaf92bc46703a5d232d3920b23f059e99471e05ae0ac9e51"),
    "c02A1": ("42", "0042", "201d", "9fcc71323f1d69c4d865e3018e7bf0fa3321c3ca1e40e5ae483e86ce20d7a7eb"),
}
_CHARSET = re.compile(rb"\bbeginbfchar\b(.*?)\bendbfchar\b", re.DOTALL)
_PAIR = re.compile(rb"<([0-9a-fA-F]{2})>\s*<([0-9a-fA-F]{4})>")

# These two Type 1 programs have the same rendered glyphs, but one has a
# damaged Unicode map and the other has none. Codes are font-local, not ASCII.
# Verified against rendered examples in PLOS ONE 0197923, 0202335, 0252540,
# 0233107 and PMC6200251. Unknown fonts/encodings/maps must pass through.
_CM_MAPS = {
    "03f6ad202bb073191a37b1c5124d9f78d4223cc0d6c80335fd8b51860303708a": None,
    "fb461586ef77c2a8b671ad21ab047e64897e85248985057cd0224224a368b234": "811e6119c3c4b775c4cf72e88b052723a29c9aaecea8b65607e85d93b287ba82",
}
_CM_SYMBOLS = {
    0: "−",
    1: "·",
    2: "×",
    3: "∗",
    4: "÷",
    6: "±",
    7: "∓",
    17: "≡",
    20: "≤",
    21: "≥",
    24: "∼",
    25: "≈",
    28: "≪",
    29: "≫",
    33: "→",
    48: "′",
    49: "∞",
    50: "∈",
    56: "∀",
    57: "∃",
    59: "∅",
    91: "∪",
    92: "∩",
    102: "{",
    103: "}",
    106: "|",
    112: "√",
    133: "(",
    134: ")",
    135: "+",
    136: "=",
    137: "[",
    138: "]",
}


_TYPE1 = {
    "TeX_CM_Maths_Symbols": (_CM_MAPS, {code + 1: (code, symbol) for code, symbol in _CM_SYMBOLS.items()}),
    "RBLMI": ({"5bb83bb37556aad62c060ac9acb8e0d30752951303c016cb5668effc4f6f2e5b": None}, {3: (49, "Δ")}),
    "PI_chars_1": (
        {
            "942e222e2c60eea4e4a2a28633673799dd634801a3130360b42e315c80dfa981": "e6b15bd4dcefde299a113871dc731531df94c1820094ed44daba8ed355f41f72"
        },
        {34: (70, "Φ")},
    ),
}


def _math_symbols(doc, fid, pages, family):
    if doc.xref_get_key(fid, "Encoding")[0] != "null":
        return []
    digest = sha256(doc.extract_font(fid)[3]).hexdigest()
    maps, glyphs = _TYPE1[family]
    if digest not in maps:
        return []
    typ, value = doc.xref_get_key(fid, "ToUnicode")
    if typ not in ("null", "xref"):
        return []
    prior = sha256(doc.xref_stream(int(value.split()[0]))).hexdigest() if typ == "xref" else None
    if prior != maps[digest]:
        return []
    entries = {}
    symbols = {}
    for page in pages:
        for span in doc[page - 1].get_texttrace():
            if span["font"].split("+")[-1] != family:
                continue
            for original, gid, *_ in span["chars"]:
                if gid in glyphs:
                    code, symbol = glyphs[gid]
                    symbols[code] = symbol
                    entries[code] = chr(code if original == 0xFFFD else original)
    if not entries:
        return []
    mapping = "\n".join(f"<{code:02x}> <{ord(symbols[code]):04x}>" for code in sorted(entries))
    cmap = f"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /VerifiedMath def /CMapType 2 def
1 begincodespacerange <00> <ff> endcodespacerange
{len(entries)} beginbfchar
{mapping}
endbfchar endcmap CMapName currentdict /CMap defineresource pop end end"""
    ref = doc.get_new_xref()
    doc.update_object(ref, "<<>>")
    doc.update_stream(ref, cmap.encode("ascii"))
    doc.xref_set_key(fid, "ToUnicode", f"{ref} 0 R")
    return [
        {
            "code": f"{code:02x}",
            "original": entries[code],
            "replacement": symbols[code],
            "font_sha256": digest,
            "font": family,
            "font_xref": fid,
            "pages": sorted(pages),
        }
        for code in sorted(entries)
    ]


def _matches(data: bytes, outlines=None) -> dict[tuple[bytes, bytes], tuple[bytes, str]]:
    from fontTools.cffLib import CFFFontSet
    from fontTools.pens.recordingPen import RecordingPen

    fonts = CFFFontSet()
    fonts.decompile(BytesIO(data), None)
    font = fonts[0]
    result = {}
    if outlines is None:
        outlines = _OUTLINES
    for name in sorted(set(font.charset) & outlines.keys()):
        code, old, new, expected = outlines[name]
        pen = RecordingPen()
        font.CharStrings[name].draw(pen)
        if sha256(repr(pen.value).encode()).hexdigest() == expected:
            result[(code.encode(), old.encode())] = (new.encode(), expected)
    return result


def _correct(cmap, verified, events):
    def section(block):
        def pair(match):
            code, old = (part.lower() for part in match.groups())
            correction = verified.get((code, old))
            if correction is None:
                return match[0]
            new, digest = correction
            events.append(
                {
                    "code": code.decode(),
                    "original": chr(int(old, 16)),
                    "replacement": chr(int(new, 16)),
                    "outline_sha256": digest,
                }
            )
            return b"<" + code + b"> <" + new + b">"

        return _PAIR.sub(pair, block[0])

    return _CHARSET.sub(section, cmap)


def _missing_map(doc, fid, family):
    """Use only matching glyphs in a known unmodified WinAnsi encoding."""
    if doc.xref_get_key(fid, "Encoding") != ("name", "/WinAnsiEncoding"):
        return []
    candidates = {
        name: (code, f"{int(code, 16):04x}", f"{ord(symbol):04x}", digest)
        for name, (code, symbol, digest) in SYMBOLS[family].items()
    }
    verified = _matches(doc.extract_font(fid)[3], candidates)
    if not verified:
        return []
    events = []
    pairs = b"\n".join(b"<" + code + b"> <" + old + b">" for code, old in sorted(verified))
    cmap = _correct(
        b"""/CIDInit /ProcSet findresource begin
12 dict begin begincmap
/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def
/CMapName /VerifiedSymbols def /CMapType 2 def
1 begincodespacerange <00> <ff> endcodespacerange
%d beginbfchar
%s
endbfchar endcmap CMapName currentdict /CMap defineresource pop end end"""
        % (len(verified), pairs),
        verified,
        events,
    )
    ref = doc.get_new_xref()
    doc.update_object(ref, "<<>>")
    doc.update_stream(ref, cmap)
    doc.xref_set_key(fid, "ToUnicode", f"{ref} 0 R")
    return events


def _supplement_quotes(doc, fid, cmap, events):
    """One verified Ryumin map omits both quotation marks but contains real Latin text elsewhere."""
    if sha256(cmap).hexdigest() != "e91472fa83f4cbaa49b03ba2b039e73c844367cdeb5a6fc9d4347d932e635c1e":
        return cmap
    typ, ref = doc.xref_get_key(fid, "Encoding")
    if typ != "xref":
        return cmap
    encoding = doc.xref_object(int(ref.split()[0])).encode()
    if sha256(encoding).hexdigest() != "8f19f37c4b5a05407b4e391efd88ed9a0aa9e1a7da772dd815257625181b8add":
        return cmap
    verified = _matches(doc.extract_font(fid)[3])
    if not {(b"3f", b"003f"), (b"42", b"0042")} <= verified.keys():
        return cmap
    extra = _correct(b"2 beginbfchar\n<3f> <003f>\n<42> <0042>\nendbfchar\n", verified, events)
    return cmap.replace(b"endcmap", extra + b"endcmap", 1)


def corrected_bytes(doc):
    """Only call on a disposable document opened from a private byte snapshot.

    Returns optional bytes to reopen (MuPDF caches font mappings), an audit trail
    and warnings. A shared ToUnicode map must never change unrelated fonts.
    """
    pages = defaultdict(set)
    math_pages = defaultdict(set)
    names = {}
    maps = defaultdict(set)
    warnings, changes = [], []
    for page in doc:
        for fid, extension, kind, name, *_ in page.get_fonts():
            if not fid:
                continue
            if fid not in names:
                names[fid] = name
                typ, value = doc.xref_get_key(fid, "ToUnicode")
                if typ == "xref":
                    maps[int(value.split()[0])].add(fid)
            if (extension, kind) == ("cff", "Type1"):
                pages[fid].add(page.number + 1)
            elif (extension, kind) == ("pfa", "Type1") and name.split("+")[-1] in _TYPE1:
                math_pages[fid].add(page.number + 1)
    for fid, used in math_pages.items():
        try:
            changes.extend(_math_symbols(doc, fid, used, names[fid].split("+")[-1]))
        except Exception as exc:  # noqa: BLE001 - keep the original on a damaged font
            warnings.append(f"font-{fid}: {type(exc).__name__}")
    for fid in pages:
        family = names[fid].split("+")[-1]
        if family not in SYMBOLS or doc.xref_get_key(fid, "ToUnicode")[0] != "null":
            continue
        try:
            for event in _missing_map(doc, fid, family):
                changes.append(dict(event, font=names[fid], font_xref=fid, pages=sorted(pages[fid])))
        except Exception as exc:  # noqa: BLE001 - keep the original on font parsing errors
            warnings.append(f"font-{fid}: {type(exc).__name__}")
    for ref, users in maps.items():
        if len(users) != 1 or not pages.keys() & users:
            continue
        fid = next(iter(users))
        try:
            cmap = doc.xref_stream(ref)
            if not cmap or b"beginbfchar" not in cmap:
                continue
            events = []
            if names[fid].split("+")[-1] == "RyuminPr6-Regular":
                updated = _supplement_quotes(doc, fid, cmap, events)
            elif any((c.lower(), u.lower()) in _SUPPORTED for c, u in _PAIR.findall(cmap)):
                verified = _matches(doc.extract_font(fid)[3])
                updated = _correct(cmap, verified, events)
            if not events:
                continue
            doc.update_stream(ref, updated)
        except Exception as exc:  # noqa: BLE001 - preserve original text for an unsupported font
            # FontTools and MuPDF expose different errors for malformed font subsets.
            warnings.append(f"font-{fid}: {type(exc).__name__}")
            continue
        changes.extend(dict(evt, font=names[fid], font_xref=fid, pages=sorted(pages[fid])) for evt in events)
    return (doc.tobytes() if changes else None), changes, warnings


_SUPPORTED = {
    (code.encode(), old.encode())
    for name, (code, old, _, _) in _OUTLINES.items()
    if name not in ("c02A0", "c02A1")
}
