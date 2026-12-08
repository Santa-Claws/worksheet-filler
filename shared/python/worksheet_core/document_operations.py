from __future__ import annotations

import json
import sqlite3
import time
from dataclasses import asdict
from pathlib import Path

from .exporter import export_completed_docx
from .generation import JsonCompletionProvider, generate_drafts
from .models import Analysis, AnswerSlot, Location, MarkedLocation
from .media import inspect_docx_media
from .operations import Operation
from .parser import analyze_docx
from .states import JobState, transition


class DocumentOperationHandler:
    """Executes DOCX work using only a claimed operation and durable job state."""

    def __init__(self, data_dir: str | Path, *, provider: JsonCompletionProvider | None = None) -> None:
        self.database_path = Path(data_dir) / "worksheet.db"
        self.provider = provider

    def __call__(self, operation: Operation) -> None:
        try:
            if operation.kind == "analyze":
                self._analyze(operation)
                return
            if operation.kind == "generate":
                self._generate(operation)
                return
            if operation.kind == "export_docx":
                self._export_docx(operation)
                return
            raise ValueError(f"unsupported operation: {operation.kind}")
        except Exception:
            self._mark_failed(operation, f"{operation.kind} failed")
            raise

    def _mark_failed(self, operation: Operation, detail: str) -> None:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
            if row is None:
                return
            current = JobState(row["status"])
            try:
                transition(current, JobState.FAILED)
            except ValueError:
                return
            db.execute("UPDATE jobs SET status=? WHERE id=?", (JobState.FAILED.value, operation.job_id))
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (operation.job_id, current.value, JobState.FAILED.value, detail, int(time.time())),
            )

    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.database_path)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=5000")
        return db

    def _analyze(self, operation: Operation) -> None:
        with self._connect() as db:
            job = db.execute("SELECT source_path, status FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
        if job is None:
            raise ValueError("job no longer exists")
        current = JobState(job["status"])
        transition(current, JobState.PARSED)
        source = Path(job["source_path"])
        analysis = analyze_docx(source)
        result = {
            "analysis": analysis.as_dict(),
            "media": [asdict(item) for item in inspect_docx_media(source, ocr_enabled=bool(operation.payload.get("ocr_enabled", False)))],
        }
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
            if row is None:
                raise ValueError("job no longer exists")
            current = JobState(row["status"])
            transition(current, JobState.PARSED)
            db.execute(
                "UPDATE jobs SET status=?, analysis_json=? WHERE id=?",
                (JobState.PARSED.value, json.dumps(result), operation.job_id),
            )
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (operation.job_id, current.value, JobState.PARSED.value, "document analysis completed", int(time.time())),
            )

    def _generate(self, operation: Operation) -> None:
        with self._connect() as db:
            job = db.execute("SELECT status, analysis_json FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
        if job is None:
            raise ValueError("job no longer exists")
        if not job["analysis_json"]:
            raise ValueError("job has not been analyzed")
        current = JobState(job["status"])
        transition(current, JobState.ANSWERING)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
            if row is None:
                raise ValueError("job no longer exists")
            current = JobState(row["status"])
            transition(current, JobState.ANSWERING)
            db.execute("UPDATE jobs SET status=? WHERE id=?", (JobState.ANSWERING.value, operation.job_id))
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (operation.job_id, current.value, JobState.ANSWERING.value, "draft generation started", int(time.time())),
            )
        if self.provider is None:
            raise ValueError("no LLM provider is configured")
        analysis = _analysis_from_dict(json.loads(job["analysis_json"])["analysis"])
        drafts = generate_drafts(
            self.provider,
            analysis,
            str(operation.payload.get("preset", "direct"))[:80],
            str(operation.payload.get("additional_instruction", ""))[:2000],
        )
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
            if row is None:
                raise ValueError("job no longer exists")
            current = JobState(row["status"])
            transition(current, JobState.NEEDS_ANSWER_REVIEW)
            db.execute(
                "UPDATE jobs SET status=?, answers_json=? WHERE id=?",
                (JobState.NEEDS_ANSWER_REVIEW.value, json.dumps(drafts), operation.job_id),
            )
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (operation.job_id, current.value, JobState.NEEDS_ANSWER_REVIEW.value, "drafts ready for review", int(time.time())),
            )

    def _export_docx(self, operation: Operation) -> None:
        with self._connect() as db:
            job = db.execute("SELECT source_path, status, analysis_json, answers_json FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
        if job is None or not job["analysis_json"]:
            raise ValueError("job is not ready for export")
        current = JobState(job["status"])
        transition(current, JobState.DOCX_READY)
        analysis = _analysis_from_dict(json.loads(job["analysis_json"])["analysis"])
        answers = {item["slot_id"]: item["answer"] for item in json.loads(job["answers_json"] or "[]") if isinstance(item, dict) and isinstance(item.get("slot_id"), str) and isinstance(item.get("answer"), str)}
        output = Path(job["source_path"]).with_name("Completed.docx")
        export_completed_docx(job["source_path"], output, analysis.answer_slots, answers)
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT status FROM jobs WHERE id=?", (operation.job_id,)).fetchone()
            if row is None:
                raise ValueError("job no longer exists")
            current = JobState(row["status"])
            transition(current, JobState.DOCX_READY)
            db.execute("UPDATE jobs SET status=?, artifact_path=? WHERE id=?", (JobState.DOCX_READY.value, str(output), operation.job_id))
            db.execute(
                "INSERT INTO job_events (job_id, old_status, new_status, detail, created_at) VALUES (?, ?, ?, ?, ?)",
                (operation.job_id, current.value, JobState.DOCX_READY.value, "DOCX exported", int(time.time())),
            )


def _analysis_from_dict(value: dict) -> Analysis:
    def location(data: dict) -> Location:
        return Location(**data)

    return Analysis(
        document_context=value.get("document_context", ""),
        answer_slots=[AnswerSlot(location=location(slot["location"]), **{key: item for key, item in slot.items() if key != "location"}) for slot in value.get("answer_slots", [])],
        ignored_image_requests=[MarkedLocation(location=location(item["location"]), **{key: nested for key, nested in item.items() if key != "location"}) for item in value.get("ignored_image_requests", [])],
        requires_user_input=[MarkedLocation(location=location(item["location"]), **{key: nested for key, nested in item.items() if key != "location"}) for item in value.get("requires_user_input", [])],
    )
