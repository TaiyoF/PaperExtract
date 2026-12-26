"""Local recognition is opt-in. Never put inferred mathematics into the quoted text."""

import re
from base64 import b64encode
from collections.abc import Callable
from io import BytesIO

import pymupdf as pdf

Recognizer = Callable[[bytes], str | None]
# Equation labels, large operators or a damaged math font, not every in-line p-value.
SIGNAL = re.compile(r"(?m)^\s*[（(]\s*\d{1,3}[a-z]?\s*[)）]\s*$|ð\d{1,3}Þ|[∑∫∏√≔]|[\ue000-\uf8ff]{2,}")


def normalize_tex(value: str) -> str:
    value = re.sub(r"<think>.*?</think>", "", value or "", flags=re.DOTALL | re.IGNORECASE).strip()
    value = re.sub(
        r"^\x60{3}(?:latex|tex|math|katex)?\s*|\s*\x60{3}$", "", value, flags=re.IGNORECASE
    ).strip()
    # A wrapped equation sometimes comes back as two displays split before a plus.
    value = re.sub(r"\$\$\s*\$\$\s*(?=[+\-=−])", " ", value)
    for left, right in (("$$", "$$"), (r"\[", r"\]"), (r"\(", r"\)"), ("$", "$")):
        if value.startswith(left) and value.endswith(right):
            inner = value[len(left) : -len(right)].strip()
            if left not in inner and right not in inner:
                value = inner
            break
    value = re.sub(r"\\eqno\s*\((\d+(?:\.\d+)*[a-z]?)\)\s*$", r"\\tag{\1}", value)
    return value if len(value) <= 4000 else ""


def prepare_image(png: bytes) -> bytes:
    """Supersample in PDF space before fitting the OCR input dimensions."""
    from PIL import Image

    with Image.open(BytesIO(png)) as source:
        if source.width <= 1024 and source.height <= 512:
            return png
        image = source.convert("RGB")
        image.thumbnail((1024, 512), Image.Resampling.LANCZOS)
        buf = BytesIO()
        image.save(buf, format="PNG", optimize=True)
        return buf.getvalue()


def recognize_local(png: bytes, request) -> str:
    """Send a formula image through the caller's local chat adapter."""
    payload = {
        "think": False,
        "stream": False,
        "keep_alive": "3m",
        "options": {"temperature": 0, "num_ctx": 4096, "num_predict": 1600},
        "messages": [
            {
                "role": "user",
                "content": "Read the actual image carefully. Output just the visible "
                "formula as raw LaTeX. Do not solve or modify it.",
                "images": [b64encode(prepare_image(png)).decode("ascii")],
            }
        ],
    }
    result = request("formula", "/api/chat", payload, timeout=90)
    return result.get("message", {}).get("content", "")


def formula_regions(page, chunk, recognizer: Recognizer | None, warnings):
    bounds = pdf.Rect(0, 0, page.cropbox.width, page.cropbox.height)
    result = []
    for box in chunk.get("page_boxes", ()):
        if box["class"] != "formula":
            continue
        region = pdf.Rect(box["bbox"]) & bounds
        if region.is_empty:
            continue
        item = {"bbox": list(region), "source": "layout", "verified": False}
        # A bare number in the equation body is not a cross-document anchor.
        # Prefer standalone labels at a physical margin of this display.
        labels = set()
        for x0, y0, x1, y1, text, *_ in page.get_text("words", clip=(region + (-4, -2, 4, 2)) & bounds):
            if x0 > region.x0 + region.width * 0.23 and x1 < region.x1 - region.width * 0.23:
                continue
            if match := re.fullmatch(r"[(（ð]([A-Za-z]?\d{1,4}[a-z]?)[)）Þ]", text):
                labels.add(match[1].lower())
        if len(labels) == 1:
            item["label"] = labels.pop()
        result.append(item)
        if recognizer is None:
            continue
        try:
            area = (region + (-3, -3, 3, 3)) & bounds
            scale = min(6, 3400 / max(area.width, area.height))
            png = page.get_pixmap(
                matrix=pdf.Matrix(scale, scale), clip=area * page.rotation_matrix, alpha=False
            ).tobytes("png")
            raw = recognizer(png)
            if raw and (tex := normalize_tex(raw)):
                item.update(tex=tex, ocr_original=raw[:8000])
            else:
                warnings.append("formula-ocr-unavailable")
        except Exception as exc:  # noqa: BLE001 - isolates a caller-supplied OCR implementation
            warnings.append(f"formula-ocr: {type(exc).__name__}")
    return result
