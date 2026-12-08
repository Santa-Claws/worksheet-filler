from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from test_core import _make_worksheet
from worksheet_core.document_operations import DocumentOperationHandler
from worksheet_core.worker import OperationRunner


class FakeProvider:
    def complete_json(self, messages: list[dict]) -> dict:
        request = json.loads(messages[-1]["content"])
        return {
            "answers": [
                {
                    "slot_id": slot["slot_id"],
                    "answer": "Worker-generated reviewed draft.",
                    "confidence": "medium",
                    "source_links": [],
                }
                for slot in request["answer_slots"]
            ]
        }


def test_generation_is_queued_then_completed_by_worker(tmp_path: Path) -> None:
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
    client.post(f"/api/jobs/{job_id}/analyze")
    analyze_operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
    assert analyze_operation is not None
    DocumentOperationHandler(data_dir)(analyze_operation)
    app.state.store.operations.complete(analyze_operation.id, "worker-a")

    queued = client.post(f"/api/jobs/{job_id}/generate", json={"preset": "direct", "additional_instruction": ""})

    assert queued.status_code == 202
    generation_operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
    assert generation_operation is not None
    DocumentOperationHandler(data_dir, provider=FakeProvider())(generation_operation)
    assert app.state.store.operations.complete(generation_operation.id, "worker-a") is True
    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "NEEDS_ANSWER_REVIEW"
    assert status["answers"][0]["answer"] == "Worker-generated reviewed draft."


def test_generation_can_be_retried_after_a_provider_failure(tmp_path: Path) -> None:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, admin_password="correct-horse")
    client = TestClient(app)
    client.post("/login", data={"password": "correct-horse"})
    document = _make_worksheet(tmp_path / "worksheet.docx")
    job_id = client.post(
        "/api/jobs/upload",
        files={"file": ("worksheet.docx", document.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    ).json()["id"]
    client.post(f"/api/jobs/{job_id}/analyze")
    analyze_operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
    assert analyze_operation is not None
    DocumentOperationHandler(data_dir)(analyze_operation)
    app.state.store.operations.complete(analyze_operation.id, "worker-a")
    client.post(f"/api/jobs/{job_id}/generate", json={"preset": "direct", "additional_instruction": ""})

    runner = OperationRunner(
        app.state.store.operations,
        worker_id="worker-a",
        lease_seconds=30,
        handler=DocumentOperationHandler(data_dir),
    )
    assert runner.run_once() is True
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "FAILED"

    retry = client.post(f"/api/jobs/{job_id}/generate", json={"preset": "student", "additional_instruction": ""})

    assert retry.status_code == 202
