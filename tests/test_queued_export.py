from __future__ import annotations

import json
import grp
import os
import stat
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
                {"slot_id": slot["slot_id"], "answer": "Approved worker draft.", "confidence": "medium", "source_links": []}
                for slot in request["answer_slots"]
            ]
        }


def test_upload_creates_a_worker_writable_job_directory(tmp_path: Path, monkeypatch) -> None:
    data_dir = tmp_path / "data"
    worker_group = grp.getgrgid(os.getgid()).gr_name
    monkeypatch.setenv("APP_WORKER_GROUP", worker_group)
    app = create_app(data_dir, admin_password="correct-horse")
    client = TestClient(app)
    client.post("/login", data={"password": "correct-horse"})
    document = _make_worksheet(tmp_path / "worksheet.docx")

    uploaded = client.post(
        "/api/jobs/upload",
        files={"file": ("worksheet.docx", document.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )

    source_path = Path(app.state.store.get(uploaded.json()["id"])["source_path"])
    mode = stat.S_IMODE(source_path.parent.stat().st_mode)
    assert source_path.parent.stat().st_gid == os.getgid()
    assert mode & stat.S_IWGRP
    assert mode & stat.S_ISGID


def test_export_is_queued_then_completed_by_worker(tmp_path: Path) -> None:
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

    for kind, handler in (("analyze", DocumentOperationHandler(data_dir)), ("generate", DocumentOperationHandler(data_dir, provider=FakeProvider()))):
        response = client.post(f"/api/jobs/{job_id}/{kind}", json={"preset": "direct", "additional_instruction": ""} if kind == "generate" else None)
        assert response.status_code == 202
        operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
        assert operation is not None
        handler(operation)
        assert app.state.store.operations.complete(operation.id, "worker-a") is True

    status = client.get(f"/api/jobs/{job_id}").json()
    answers = {item["slot_id"]: item["answer"] for item in status["answers"]}
    approved = client.post(f"/api/jobs/{job_id}/approve", json={"answers": answers})
    assert approved.status_code == 200

    queued = client.post(f"/api/jobs/{job_id}/export-docx", json={"answers": {}})

    assert queued.status_code == 202
    operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
    assert operation is not None
    DocumentOperationHandler(data_dir)(operation)
    assert app.state.store.operations.complete(operation.id, "worker-a") is True
    exported = client.get(f"/api/jobs/{job_id}").json()
    assert exported["status"] == "DOCX_READY"
    artifact = client.get(f"/api/jobs/{job_id}/artifact")
    assert artifact.status_code == 200
    assert artifact.content[:2] == b"PK"
