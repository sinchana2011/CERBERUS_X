"""Scan-to-searchable-PDF and OCR preview helpers for CERBERUS-X."""

from __future__ import annotations

import io
import logging
from typing import Any

from PIL import Image, ImageOps

from core.extractor import _preprocess_for_ocr, _run_ocr, ocr_status

logger = logging.getLogger(__name__)

LOW_CONFIDENCE_THRESHOLD = 65.0


def preview_scanned_pages(pages: list[tuple[str, bytes]]) -> dict[str, Any]:
    """Run OCR on a list of ``(filename, image_bytes)`` and return per-page text and confidence."""
    available, message = ocr_status()
    results: list[dict[str, Any]] = []
    combined_parts: list[str] = []

    if not available:
        return {
            "ocr_available": False,
            "ocr_message": message,
            "pages": [
                {
                    "page": idx + 1,
                    "filename": name or f"page_{idx + 1}.png",
                    "text": "",
                    "confidence": None,
                    "low_confidence": False,
                    "warning": f"OCR unavailable: {message}",
                }
                for idx, (name, _) in enumerate(pages)
            ],
            "combined_text": "",
        }

    for idx, (name, data) in enumerate(pages):
        page_num = idx + 1
        fname = name or f"page_{page_num}.png"
        try:
            with Image.open(io.BytesIO(data)) as img:
                img.load()
                rgb = ImageOps.exif_transpose(img).convert("RGB")
            text, conf = _run_ocr(rgb)
            rgb.close()
            low_conf = conf is not None and conf < LOW_CONFIDENCE_THRESHOLD
            warning = (
                f"Low OCR confidence ({conf:.1f}%); flagged for manual review."
                if low_conf
                else (None if text.strip() else "OCR ran but found no text on this page.")
            )
            results.append(
                {
                    "page": page_num,
                    "filename": fname,
                    "text": text.strip(),
                    "confidence": round(conf, 1) if conf is not None else None,
                    "low_confidence": low_conf,
                    "warning": warning,
                }
            )
            if text.strip():
                combined_parts.append(f"--- Page {page_num} ---\n{text.strip()}")
        except Exception as exc:
            logger.warning("Scan preview OCR failed on page %d (%s): %s", page_num, fname, exc)
            results.append(
                {
                    "page": page_num,
                    "filename": fname,
                    "text": "",
                    "confidence": None,
                    "low_confidence": False,
                    "warning": f"OCR failed on page {page_num}: {exc}",
                }
            )

    return {
        "ocr_available": True,
        "ocr_message": message,
        "pages": results,
        "combined_text": "\n\n".join(combined_parts),
    }


def build_searchable_pdf(pages: list[tuple[str, bytes]]) -> bytes:
    """Combine scanned page images into a single searchable PDF using Tesseract + PyMuPDF."""
    import pymupdf as fitz

    available, _ = ocr_status()
    out_pdf = fitz.open()
    try:
        for idx, (name, data) in enumerate(pages):
            with Image.open(io.BytesIO(data)) as img:
                img.load()
                rgb = ImageOps.exif_transpose(img).convert("RGB")

            if available:
                try:
                    import pytesseract

                    processed = _preprocess_for_ocr(rgb)
                    pdf_bytes = pytesseract.image_to_pdf_or_hocr(
                        processed, extension="pdf", timeout=30
                    )
                    processed.close()
                    page_doc = fitz.open("pdf", pdf_bytes)
                    out_pdf.insert_pdf(page_doc)
                    page_doc.close()
                    rgb.close()
                    continue
                except Exception as exc:
                    logger.warning(
                        "Searchable PDF OCR layer failed on page %d (%s), falling back to image page: %s",
                        idx + 1,
                        name,
                        exc,
                    )

            # Fallback: embed image page directly
            buf = io.BytesIO()
            rgb.save(buf, format="PNG")
            w, h = rgb.size
            rgb.close()
            page = out_pdf.new_page(width=w, height=h)
            page.insert_image(fitz.Rect(0, 0, w, h), stream=buf.getvalue())

        return out_pdf.tobytes(deflate=True)
    finally:
        out_pdf.close()
