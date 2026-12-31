"""Acceptance tests for CERBERUS-X Entity Extraction, Claim Extraction, and Conflict Detection."""

from __future__ import annotations

from pathlib import Path

import pymupdf as fitz
import pytest
from fastapi.testclient import TestClient

from backend.config import BackendSettings
from backend.main import create_app


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    cfg = BackendSettings(
        db_path=tmp_path / "acceptance.db",
        upload_dir=tmp_path / "uploads",
    )
    return TestClient(create_app(cfg))


def test_ananya_rao_acceptance_txt_and_pdf(client: TestClient) -> None:
    doc_a_text = (
        "Employee: Ananya Rao\n"
        "Employee ID: EMP-2048\n"
        "Designation: Software Engineer II\n"
        "Annual Fixed Salary: INR 12,00,000\n"
        "Annual Leave: 24 days\n"
        "Notice Period: 60 days\n"
    )
    doc_b_text = (
        "Employee: Ananya Rao\n"
        "Employee ID: EMP-2048\n"
        "Designation: Senior Software Engineer\n"
        "Annual Fixed Salary: INR 14,40,000\n"
        "Annual Leave: 24 days\n"
        "Notice Period: 90 days\n"
    )

    # Create PDF for Doc B
    pdf_doc = fitz.open()
    page = pdf_doc.new_page()
    page.insert_text((72, 72), doc_b_text, fontsize=12)
    doc_b_pdf = pdf_doc.tobytes()
    pdf_doc.close()

    resp = client.post(
        "/api/upload",
        files=[
            ("files", ("doc_a.txt", doc_a_text.encode("utf-8"), "text/plain")),
            ("files", ("doc_b.pdf", doc_b_pdf, "application/pdf")),
        ],
    )
    assert resp.status_code == 201
    data = resp.json()
    assert data["counts"]["documents"] == 2
    assert data["counts"]["entities"] >= 1
    assert data["counts"]["claims"] == 10
    assert data["counts"]["conflicts"] == 3

    analysis_id = data["analysis_id"]
    conflicts_resp = client.get(f"/api/analysis/{analysis_id}/conflicts")
    assert conflicts_resp.status_code == 200
    conflicts = conflicts_resp.json()["conflicts"]
    predicates = {c["predicate"] for c in conflicts}
    assert predicates == {"annual_salary", "designation", "notice_period"}
    assert "annual_leave" not in predicates
    assert "employee_id" not in predicates


def test_legitimate_temporal_update_classified_as_temporal_change(client: TestClient) -> None:
    doc_a = (
        "Date: 2025-01-01\n"
        "Employee: Ananya Rao\n"
        "Annual Fixed Salary: INR 12,00,000\n"
    )
    doc_b = (
        "Date: 2025-07-01\n"
        "Employee: Ananya Rao\n"
        "Annual Fixed Salary: INR 14,40,000\n"
    )
    resp = client.post(
        "/api/upload",
        files=[
            ("files", ("offer_jan.txt", doc_a.encode("utf-8"), "text/plain")),
            ("files", ("revision_jul.txt", doc_b.encode("utf-8"), "text/plain")),
        ],
    )
    assert resp.status_code == 201
    analysis_id = resp.json()["analysis_id"]
    conflicts = client.get(f"/api/analysis/{analysis_id}/conflicts").json()["conflicts"]
    assert len(conflicts) == 1
    assert conflicts[0]["conflict_type"] == "temporal_change"
    assert conflicts[0]["severity"] == "low"
