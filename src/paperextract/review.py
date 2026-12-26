"""Optional second opinion. Docling only sees a local, in-memory PDF."""

import os
from hashlib import sha256
from importlib.metadata import version
from io import BytesIO


def review(doc, path):
    targets = [p for p in doc.pages if p.warnings or any(t["irregular"] for t in p.tables)]
    if not targets:
        return
    snapshot = path.read_bytes()
    if sha256(snapshot).hexdigest() != doc.sha256:
        raise ValueError("PDF changed before review")
    # The CLI runs in a dedicated process. Do not fetch models or use remote services.
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1")
    try:
        from docling.datamodel.accelerator_options import AcceleratorDevice, AcceleratorOptions
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling_core.types.io import DocumentStream
    except ImportError as exc:
        raise ImportError("optional review requires Docling and local model files") from exc
    pipeline = PdfPipelineOptions(
        do_ocr=False,
        do_table_structure=True,
        enable_remote_services=False,
        accelerator_options=AcceleratorOptions(num_threads=3, device=AcceleratorDevice.CPU),
    )
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline)}
    )
    doc.engine["review"] = {"docling": version("docling")}
    for page in targets:
        try:
            stream = DocumentStream(name="review.pdf", stream=BytesIO(snapshot))
            result = converter.convert(stream, page_range=(page.number, page.number))
            page.review_text = result.document.export_to_markdown()
        except Exception as exc:  # noqa: BLE001 - optional independent model; keep the primary extraction
            page.warnings.append(f"docling: {type(exc).__name__}")
