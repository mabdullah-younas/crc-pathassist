"""Integration tests for CRC-PathAssist FastAPI endpoints, upload cleanup, and security."""

from __future__ import annotations

import io
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

import api

client = TestClient(api.app)


def _png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(200, 140, 180)).save(buf, format="PNG")
    return buf.getvalue()


def test_health_endpoint():
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ok"
    assert "model" in body
    assert "n_patches" in body
    assert "patch_size" in body


def test_generate_mock_mode_without_files():
    resp = client.post(
        "/api/generate",
        data={"case_id": "DEMO_001", "pT": "pT3", "pN": "N0", "stage": "II"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["case_id"] == "DEMO_001"
    assert body["report"]["_mock"] is True
    assert body["survival"]["_mock"] is True


def test_generate_with_uploaded_patch_cleans_up_temp_files():
    before = set(api.TEMP_DIR.iterdir())
    fake_report = api._mock_smart_report({"pT": "pT3", "pN": "N0"})
    fake_survival = api._mock_survival()

    with (
        patch.object(api, "run_smart_report", return_value=fake_report) as mock_rep,
        patch.object(api, "run_survival_prediction", return_value=fake_survival) as mock_surv,
    ):
        resp = client.post(
            "/api/generate",
            files=[("files", ("case01_front.png", _png_bytes(), "image/png"))],
            data={"case_id": "CASE_01", "pT": "pT3", "pN": "N0", "stage": "2"},
        )

    assert resp.status_code == 200
    assert mock_rep.called
    assert mock_surv.called
    after = set(api.TEMP_DIR.iterdir())
    assert after == before, "Temporary uploaded patches were not deleted after inference"


def test_upload_rejects_disallowed_extension():
    resp = client.post(
        "/api/smart-report",
        files=[("files", ("evil.txt", b"hello", "text/plain"))],
        data={"case_id": "CASE_02"},
    )
    assert resp.status_code == 400
    assert "Unsupported file extension" in resp.json()["detail"]


def test_pdf_endpoint_blocks_path_traversal():
    resp = client.get("/api/pdf/..evil")
    assert resp.status_code == 400
    resp_not_found = client.get("/api/pdf/NONEXISTENT_CASE_999")
    assert resp_not_found.status_code == 404
