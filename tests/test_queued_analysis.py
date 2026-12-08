from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from test_core import _make_worksheet
from worksheet_core.document_operations import DocumentOperationHandler


def test_analyze_is_queued_then_completed_by_worker(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, admin_password="correct-horse")
    client = TestClient(app)
    client.post("/login", data={"password": "correct-horse"})
    document = _make_worksheet(tmp_path / "worksheet.docx")
    uploaded = client.post(
        "/api/jobs/upload",
        files={"file": ("worksheet.docx", document.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    job_id = uploaded.json()["id"]

    queued = client.post(f"/api/jobs/{job_id}/analyze")

    assert queued.status_code == 202
    assert queued.json()["status"] == "UPLOADED"
    operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
    assert operation is not None
    DocumentOperationHandler(data_dir)(operation)
    assert app.state.store.operations.complete(operation.id, "worker-a") is True

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "PARSED"
    assert len(status["analysis"]["analysis"]["answer_slots"]) == 2
