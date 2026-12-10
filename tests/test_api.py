from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from test_core import _make_worksheet


def test_export_rejects_unapproved_answers(tmp_path: Path) -> None:
    source = _make_worksheet(tmp_path / "worksheet.docx")
    client = TestClient(create_app(tmp_path / "runtime", admin_password="correct-horse"))

    assert client.get("/health").json() == {"status": "ok"}
    assert client.post("/login", data={"password": "wrong"}).status_code == 401
    assert client.post("/login", data={"password": "correct-horse"}, follow_redirects=False).status_code == 303

    upload = client.post(
        "/api/jobs/upload",
        files={"file": (source.name, source.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert upload.status_code == 201
    job_id = upload.json()["id"]

    analysis = client.post(f"/api/jobs/{job_id}/analyze")
    assert analysis.status_code == 202
    assert analysis.json()["status"] == "UPLOADED"

    exported = client.post(f"/api/jobs/{job_id}/export-docx", json={"answers": {}})
    assert exported.status_code == 409
    assert "approve" in exported.json()["detail"]


def test_dashboard_redirects_unauthenticated_browsers_to_login(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path, admin_password="correct-horse"), follow_redirects=False)

    page = client.get("/")

    assert page.status_code == 303
    assert page.headers["location"] == "/login"


def test_dashboard_exposes_upload_and_review_controls(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path, admin_password="correct-horse"))
    client.post("/login", data={"password": "correct-horse"})
    page = client.get("/browser")
    assert page.status_code == 200
    assert page.headers["cache-control"] == "no-store"
    assert 'id="upload-form"' in page.text
    assert 'id="use-current-google-doc"' in page.text
    assert 'Generate drafts' in page.text
    assert 'Approve reviewed answers' in page.text
    assert 'Export DOCX' in page.text
    assert 'waitForAnalysis' in page.text
    assert 'waitForGeneration' in page.text
    assert '/api/jobs/import-current-google-doc' in page.text


def test_dashboard_exposes_guided_google_docs_write_controls(tmp_path: Path) -> None:
    client = TestClient(create_app(tmp_path, admin_password="correct-horse"))
    client.post("/login", data={"password": "correct-horse"})

    page = client.get("/browser")

    assert 'id="docs-target"' in page.text
    assert 'id="prepare-server-write"' in page.text
    assert 'id="type-server-answer"' in page.text
    assert 'id="open-server-browser"' in page.text
    assert 'id="typing-mode"' in page.text
    assert 'id="inter-answer-delay"' in page.text
    assert '/server-browser/prepare' in page.text
    assert '/server-browser/type' in page.text
    assert '/api/browser/connect' in page.text
    assert 'man-typer' not in page.text


def test_password_file_is_used_when_no_test_password_is_supplied(tmp_path: Path, monkeypatch) -> None:
    secret = tmp_path / "admin_password"
    secret.write_text("secret-from-file\n")
    monkeypatch.setenv("ADMIN_PASSWORD_FILE", str(secret))
    client = TestClient(create_app(tmp_path / "runtime"))

    assert client.post("/login", data={"password": "secret-from-file"}, follow_redirects=False).status_code == 303
    assert client.post("/login", data={"password": "change-me"}).status_code == 401


def test_application_refuses_to_start_without_a_password_secret(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.delenv("ADMIN_PASSWORD_FILE", raising=False)
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD_FILE"):
        create_app(tmp_path / "runtime")
