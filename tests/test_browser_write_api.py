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
                    "answer": f"Reviewed answer {index}",
                    "confidence": "medium",
                    "source_links": [],
                }
                for index, slot in enumerate(request["answer_slots"], start=1)
            ]
        }


def _approved_job(tmp_path: Path, *, writer_request=None) -> tuple[TestClient, str]:
    data_dir = tmp_path / "data"
    app = create_app(data_dir, admin_password="correct-horse", llm_provider=FakeProvider(), writer_request=writer_request)
    client = TestClient(app)
    client.post("/login", data={"password": "correct-horse"})
    document = _make_worksheet(tmp_path / "worksheet.docx")
    uploaded = client.post(
        "/api/jobs/upload",
        files={"file": ("worksheet.docx", document.read_bytes(), "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    job_id = uploaded.json()["id"]
    for kind, handler in (("analyze", DocumentOperationHandler(data_dir)), ("generate", DocumentOperationHandler(data_dir, provider=FakeProvider()))):
        response = client.post(
            f"/api/jobs/{job_id}/{kind}",
            json={"preset": "direct", "additional_instruction": ""} if kind == "generate" else None,
        )
        assert response.status_code == 202
        operation = app.state.store.operations.claim_next("worker-a", lease_seconds=30)
        assert operation is not None
        handler(operation)
        assert app.state.store.operations.complete(operation.id, "worker-a") is True
    assert client.post(f"/api/jobs/{job_id}/approve", json={"answers": {}}).status_code == 200
    return client, job_id


def test_approved_job_creates_an_ordered_expiring_google_docs_write_package(tmp_path: Path) -> None:
    client, job_id = _approved_job(tmp_path)

    prepared = client.post(
        f"/api/jobs/{job_id}/browser-write/prepare",
        json={"target_url": "https://docs.google.com/document/d/test-document-id/edit"},
    )

    assert prepared.status_code == 201
    package = prepared.json()
    assert package["version"] == 1
    assert package["target"] == {"origin": "https://docs.google.com", "document_id": "test-document-id"}
    assert package["expires_at"] > 0
    assert package["session_id"]
    assert package["session_secret"]
    assert [entry["sequence"] for entry in package["entries"]] == [1, 2]
    assert [entry["answer"] for entry in package["entries"]] == ["Reviewed answer 1", "Reviewed answer 2"]
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "BROWSER_WRITING"


def test_browser_write_checkpoint_rejects_an_out_of_order_entry(tmp_path: Path) -> None:
    client, job_id = _approved_job(tmp_path)
    package = client.post(
        f"/api/jobs/{job_id}/browser-write/prepare",
        json={"target_url": "https://docs.google.com/document/d/test-document-id/edit"},
    ).json()

    checkpoint = client.post(
        f"/api/jobs/{job_id}/browser-write/checkpoint",
        json={
            "session_id": package["session_id"],
            "session_secret": package["session_secret"],
            "sequence": 2,
            "outcome": "written",
        },
    )

    assert checkpoint.status_code == 409
    assert "order" in checkpoint.json()["detail"]


def test_browser_write_completes_only_after_each_entry_is_confirmed_in_order(tmp_path: Path) -> None:
    client, job_id = _approved_job(tmp_path)
    package = client.post(
        f"/api/jobs/{job_id}/browser-write/prepare",
        json={"target_url": "https://docs.google.com/document/d/test-document-id/edit"},
    ).json()

    first = client.post(
        f"/api/jobs/{job_id}/browser-write/checkpoint",
        json={"session_id": package["session_id"], "session_secret": package["session_secret"], "sequence": 1, "outcome": "written"},
    )
    second = client.post(
        f"/api/jobs/{job_id}/browser-write/checkpoint",
        json={"session_id": package["session_id"], "session_secret": package["session_secret"], "sequence": 2, "outcome": "written"},
    )

    assert first.json() == {"status": "BROWSER_WRITING", "completed": False}
    assert second.json() == {"status": "COMPLETED", "completed": True}
    status = client.get(f"/api/jobs/{job_id}").json()
    assert status["status"] == "COMPLETED"
    assert any(event["detail"] == "browser write entry 1 confirmed" for event in status["events"])


def test_paused_browser_write_resumes_with_only_unconfirmed_entries(tmp_path: Path) -> None:
    client, job_id = _approved_job(tmp_path)
    package = client.post(
        f"/api/jobs/{job_id}/browser-write/prepare",
        json={"target_url": "https://docs.google.com/document/d/test-document-id/edit"},
    ).json()
    confirmed = client.post(
        f"/api/jobs/{job_id}/browser-write/checkpoint",
        json={"session_id": package["session_id"], "session_secret": package["session_secret"], "sequence": 1, "outcome": "written"},
    )
    assert confirmed.json() == {"status": "BROWSER_WRITING", "completed": False}
    paused = client.post(
        f"/api/jobs/{job_id}/browser-write/checkpoint",
        json={"session_id": package["session_id"], "session_secret": package["session_secret"], "sequence": 2, "outcome": "paused"},
    )
    assert paused.json() == {"status": "PAUSED", "completed": False}

    resumed = client.post(
        f"/api/jobs/{job_id}/browser-write/prepare",
        json={"target_url": "https://docs.google.com/document/d/test-document-id/edit"},
    )

    assert resumed.status_code == 201
    assert resumed.json()["entry_count"] == 2
    assert [entry["sequence"] for entry in resumed.json()["entries"]] == [2]


def test_server_browser_writes_reviewed_answers_only_after_a_server_prepare(tmp_path: Path) -> None:
    calls: list[tuple[str, dict]] = []

    def writer_request(path: str, payload: dict) -> dict:
        calls.append((path, payload))
        return {"status": "completed"}

    client, job_id = _approved_job(tmp_path, writer_request=writer_request)

    prepared = client.post(
        f"/api/jobs/{job_id}/server-browser/prepare",
        json={"target_url": "https://docs.google.com/document/d/test-document-id/edit"},
    )
    first = client.post(
        f"/api/jobs/{job_id}/server-browser/type",
        json={"sequence": 1, "settings": {"mode": "normal"}},
    )

    assert prepared.status_code == 201
    assert "session_secret" not in prepared.json()
    assert prepared.json()["next_entry"]["answer"] == "Reviewed answer 1"
    assert first.json() == {"status": "BROWSER_WRITING", "completed": False, "next_sequence": 2}
    assert calls == [
        ("/browser/navigate", {"targetUrl": "https://docs.google.com/document/d/test-document-id/edit"}),
        ("/browser/type", {"targetUrl": "https://docs.google.com/document/d/test-document-id/edit", "text": "Reviewed answer 1", "settings": {"mode": "normal"}}),
    ]


def test_current_server_browser_document_can_start_a_job_without_uploading_a_docx(tmp_path: Path) -> None:
    document = _make_worksheet(tmp_path / "current-google-doc.docx")
    exported: list[bool] = []

    def export_current_document() -> tuple[bytes, str]:
        exported.append(True)
        return document.read_bytes(), "test-current-document"

    app = create_app(
        tmp_path / "data",
        admin_password="correct-horse",
        llm_provider=FakeProvider(),
        writer_document_export=export_current_document,
    )
    client = TestClient(app)
    client.post("/login", data={"password": "correct-horse"})

    imported = client.post("/api/jobs/import-current-google-doc")

    assert imported.status_code == 201
    assert imported.json()["status"] == "UPLOADED"
    assert imported.json()["target_url"] == "https://docs.google.com/document/d/test-current-document/edit"
    assert imported.json()["operation_id"]
    assert exported == [True]


def test_write_packages_classify_canonical_anchors_and_manual_cells(tmp_path: Path) -> None:
    client, job_id = _approved_job(tmp_path)
    package = client.post(f'/api/jobs/{job_id}/browser-write/prepare', json={
        'target_url': 'https://docs.google.com/document/d/test-document-id/edit',
    }).json()
    assert [entry['anchor'] for entry in package['entries']] == ['[Answer Here]', None]
    assert [entry['auto_replace'] for entry in package['entries']] == [True, False]
    assert all('location' in entry for entry in package['entries'])
