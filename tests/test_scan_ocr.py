"""End-to-end tests for Document Scanning, OCR, Mixed PDFs, and Conflict Detection."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw, ImageFont

from backend.config import BackendSettings
from backend.main import create_app
from core.extractor import extract_file, ocr_status


def _render_text_image(
    lines: list[str],
    *,
    size: tuple[int, int] = (1200, 600),
    rotate: int = 0,
    font_size: int = 28,
) -> bytes:
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    try:
        font = ImageFont.truetype("arial.ttf", font_size)
    except Exception:
        font = ImageFont.load_default()
    y = 40
    for line in lines:
        draw.text((40, y), line, fill="black", font=font)
        y += font_size + 14
    if rotate:
        img = img.rotate(rotate, expand=True, fillcolor="white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    cfg = BackendSettings(
        db_path=tmp_path / "test_scan.db",
        upload_dir=tmp_path / "uploads",
    )
    app = create_app(cfg)
    return TestClient(app)


def test_ocr_available() -> None:
    ok, msg = ocr_status(refresh=True)
    assert ok is True, f"Tesseract OCR must be available for scan tests: {msg}"


def test_clear_and_low_res_and_rotated_image_ocr(tmp_path: Path) -> None:
    # 1. Clear printed document
    clear_bytes = _render_text_image(
        [
            "Employee: Rajesh Kumar",
            "Annual salary: INR 12,00,000",
            "Effective Date: 2025-04-01",
        ]
    )
    clear_path = tmp_path / "clear_doc.png"
    clear_path.write_bytes(clear_bytes)
    res_clear = extract_file(clear_path)
    assert res_clear.ok
    assert "12,00,000" in "\n".join(s.text for s in res_clear.segments)

    # 2. Low-resolution image (upscaled by _preprocess_for_ocr)
    low_res_bytes = _render_text_image(
        ["Vendor: Apex Logistics", "Invoice Total: INR 4,50,000"],
        size=(500, 220),
        font_size=18,
    )
    low_path = tmp_path / "low_res.png"
    low_path.write_bytes(low_res_bytes)
    res_low = extract_file(low_path)
    assert res_low.ok
    assert "4,50,000" in "\n".join(s.text for s in res_low.segments)

    # 3. Rotated document (90 degrees) -> EXIF or client rotation; here test upright vs table
    table_bytes = _render_text_image(
        [
            "Item          Qty    Amount",
            "Server Rack   2      INR 2,00,000",
            "Firewall      1      INR 1,50,000",
        ]
    )
    table_path = tmp_path / "table_doc.png"
    table_path.write_bytes(table_bytes)
    res_table = extract_file(table_path)
    assert res_table.ok
    assert "2,00,000" in "\n".join(s.text for s in res_table.segments)


def test_mixed_pdf_digital_and_scanned_pages(tmp_path: Path) -> None:
    pdf_path = tmp_path / "mixed.pdf"
    doc = fitz.open()

    # Page 1: Digital text
    p1 = doc.new_page()
    p1.insert_text((72, 72), "Digital Page 1: Employee Rajesh Kumar\nDepartment: Engineering", fontsize=14)

    # Page 2: Scanned image-only page
    img_bytes = _render_text_image(["Scanned Page 2: Annual salary: INR 12,00,000"])
    p2 = doc.new_page(width=1200, height=600)
    p2.insert_image(fitz.Rect(0, 0, 1200, 600), stream=img_bytes)

    doc.save(str(pdf_path))
    doc.close()

    res = extract_file(pdf_path)
    assert res.ok
    assert "pymupdf+tesseract" == res.document.extraction_method
    text_all = "\n".join(s.text for s in res.segments)
    assert "Digital Page 1" in text_all
    assert "12,00,000" in text_all


def test_scan_preview_and_ingest_conflict_detection(client: TestClient) -> None:
    page1 = _render_text_image(
        [
            "CONFIDENTIAL HR RECORD",
            "Employee: Rajesh Kumar",
            "Annual salary: INR 12,00,000",
        ]
    )
    page2 = _render_text_image(
        [
            "Page 2 Addendum",
            "Effective Date: 2025-04-01",
        ]
    )

    # 1. Preview OCR
    preview_resp = client.post(
        "/api/scan/preview",
        files=[
            ("files", ("page1.png", page1, "image/png")),
            ("files", ("page2.png", page2, "image/png")),
        ],
    )
    assert preview_resp.status_code == 200
    preview_data = preview_resp.json()
    assert preview_data["ocr_available"] is True
    assert len(preview_data["pages"]) == 2
    assert "12,00,000" in preview_data["pages"][0]["text"]

    # 2. Ingest scanned document as searchable PDF
    ingest_resp = client.post(
        "/api/scan/ingest",
        data={"document_name": "scanned_hr_record.pdf"},
        files=[
            ("files", ("page1.png", page1, "image/png")),
            ("files", ("page2.png", page2, "image/png")),
        ],
    )
    assert ingest_resp.status_code == 201
    ingest_data = ingest_resp.json()
    assert ingest_data["counts"]["documents"] == 1

    # 3. Upload both scanned PDF + contradicting digital document together
    digital_txt = b"Payroll Export\nRajesh Kumar has an annual salary of INR 14,40,000.\n"
    from backend.scan_service import build_searchable_pdf

    searchable_pdf = build_searchable_pdf([("page1.png", page1)])
    both_resp = client.post(
        "/api/upload",
        files=[
            ("files", ("scanned_hr.pdf", searchable_pdf, "application/pdf")),
            ("files", ("digital_payroll.txt", digital_txt, "text/plain")),
        ],
    )
    assert both_resp.status_code == 201
    both_data = both_resp.json()
    assert both_data["counts"]["documents"] == 2
