from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from test_core import _make_worksheet
from worksheet_core.document_operations import DocumentOperationHandler


class FakeProvider:
    def complete_json(self, messages: list[dict]) -> dict:
        request = json.loads(messages[-1]["content"])
        return {
            "answers": [
                {
                    "slot_id": slot["slot_id"],
                    "answer": "A concise, grounded draft.",
                    "confidence": "medium",
                    "source_links": ["https://example.edu/source"],
                }
                for slot in request["answer_slots"]
            ]
        }


def test_generated_answers_are_persisted_and_can_be_exported(tmp_path: Path) -> None:
    app = create_app(tmp_path / "data", admin_password="correct-horse", llm_provider=FakeProvider())
    client = TestClient(app)
    client.post("/login", data={"password": "correct-horse"})
    document = _make_worksheet(tmp_path / "worksheet.docx")

    uploaded = client.post("/api/jobs/upload", files={"file": ("worksheet.docx", document.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")})
    job_id = uploaded.json()["id"]
    queued = client.post(f"/api/jobs/{job_id}/analyze")
    assert queued.status_code == 202
    operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
    assert operation is not None
    DocumentOperationHandler(tmp_path / "data")(operation)
    assert app.state.store.operations.complete(operation.id, "worker-a") is True

    queued_generation = client.post(f"/api/jobs/{job_id}/generate", json={"preset": "direct", "additional_instruction": ""})
    assert queued_generation.status_code == 202
    generation_operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
    assert generation_operation is not None
    DocumentOperationHandler(tmp_path / "data", provider=FakeProvider())(generation_operation)
    assert app.state.store.operations.complete(generation_operation.id, "worker-a") is True

    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "NEEDS_ANSWER_REVIEW"
    assert status["answers"][0]["answer"] == "A concise, grounded draft."
    assert [event["new_status"] for event in status["events"]] == ["UPLOADED", "PARSED", "ANSWERING", "NEEDS_ANSWER_REVIEW"]

    approved = client.post(f"/api/jobs/{job_id}/approve", json={"answers": {}})
    assert approved.status_code == 200
    assert approved.json()["status"] == "APPROVED"

    exported = client.post(f"/api/jobs/{job_id}/export-docx", json={"answers": {}})
    assert exported.status_code == 202
