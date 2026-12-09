from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass(frozen=True)
class Operation:
    id: int
    job_id: str
    kind: str
    payload: dict[str, Any]
    attempt: int
    lease_owner: str
    lease_expires_at: int


class OperationQueue:
    """Small SQLite-backed operation queue with exclusive, expiring leases."""

    def __init__(self, database_path: str | Path, *, clock: Callable[[], float] = time.time) -> None:
        self.database_path = Path(database_path)
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock
        with self._connect() as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS operations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    payload_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempt INTEGER NOT NULL DEFAULT 0,
                    lease_owner TEXT,
                    lease_expires_at INTEGER,
                    created_at INTEGER NOT NULL,
                    completed_at INTEGER,
                    error_detail TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS operations_claimable
                    ON operations(status, lease_expires_at, id);
                CREATE UNIQUE INDEX IF NOT EXISTS active_operations_per_job
                    ON operations(job_id, kind)
                    WHERE status IN ('queued', 'running');
                """
            )
            columns = {row[1] for row in db.execute("PRAGMA table_info(operations)")}
            if "error_detail" not in columns:
                db.execute("ALTER TABLE operations ADD COLUMN error_detail TEXT NOT NULL DEFAULT ''")

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        db = sqlite3.connect(self.database_path)
        try:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("PRAGMA busy_timeout=5000")
            with db:
                yield db
        finally:
            # sqlite's own context manager commits/rolls back but does not close.
            db.close()

    def enqueue(self, job_id: str, kind: str, payload: dict[str, Any] | None = None) -> int:
        if not job_id or not kind:
            raise ValueError("job_id and kind are required")
        with self._connect() as db:
            db.execute(
                """
                INSERT INTO operations (job_id, kind, payload_json, created_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT DO NOTHING
                """,
                (job_id, kind, json.dumps(payload or {}, separators=(",", ":")), int(self.clock())),
            )
            row = db.execute(
                """
                SELECT id FROM operations
                WHERE job_id=? AND kind=? AND status IN ('queued', 'running')
                ORDER BY id LIMIT 1
                """,
                (job_id, kind),
            ).fetchone()
        if row is None:
            raise RuntimeError("operation insertion did not return an identifier")
        return int(row["id"])

    def claim_next(self, worker_id: str, *, lease_seconds: int) -> Operation | None:
        if not worker_id or lease_seconds <= 0:
            raise ValueError("worker_id and a positive lease duration are required")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            row = db.execute(
                """
                SELECT id, job_id, kind, payload_json, attempt
                FROM operations
                WHERE status = 'queued' OR (status = 'running' AND lease_expires_at <= ?)
                ORDER BY id
                LIMIT 1
                """,
                (now,),
            ).fetchone()
            if row is None:
                return None
            expiry = now + lease_seconds
            db.execute(
                """
                UPDATE operations
                SET status='running', attempt=?, lease_owner=?, lease_expires_at=?
                WHERE id=?
                """,
                (row["attempt"] + 1, worker_id, expiry, row["id"]),
            )
        return Operation(
            id=row["id"],
            job_id=row["job_id"],
            kind=row["kind"],
            payload=json.loads(row["payload_json"]),
            attempt=row["attempt"] + 1,
            lease_owner=worker_id,
            lease_expires_at=expiry,
        )

    def complete(self, operation_id: int, worker_id: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            cursor = db.execute(
                """
                UPDATE operations
                SET status='completed', completed_at=?, lease_owner=NULL, lease_expires_at=NULL
                WHERE id=? AND status='running' AND lease_owner=? AND lease_expires_at>?
                """,
                (now, operation_id, worker_id, now),
            )
        return cursor.rowcount == 1

    def fail(self, operation_id: int, worker_id: str, detail: str) -> bool:
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            cursor = db.execute(
                """
                UPDATE operations
                SET status='failed', error_detail=?, lease_owner=NULL, lease_expires_at=NULL
                WHERE id=? AND status='running' AND lease_owner=? AND lease_expires_at>?
                """,
                (detail[:500], operation_id, worker_id, now),
            )
        return cursor.rowcount == 1

    def owns_operation(self, operation_id: int, worker_id: str) -> bool:
        """Check a live lease before a cooperative handler performs side effects.

        This is a snapshot, not fencing of an external browser action. Handlers
        must stop on False (or a database error) and check between actions.
        Worker identifiers must be unique per runner instance.
        """
        with self._connect() as db:
            row = db.execute(
                """
                SELECT 1 FROM operations
                WHERE id=? AND status='running' AND lease_owner=? AND lease_expires_at>?
                """,
                (operation_id, worker_id, int(self.clock())),
            ).fetchone()
        return row is not None

    def status(self, operation_id: int) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT status FROM operations WHERE id=?", (operation_id,)).fetchone()
        return None if row is None else str(row["status"])

    def heartbeat(self, operation_id: int, worker_id: str, *, lease_seconds: int) -> bool:
        if lease_seconds <= 0:
            raise ValueError("a positive lease duration is required")
        with self._connect() as db:
            db.execute("BEGIN IMMEDIATE")
            now = int(self.clock())
            cursor = db.execute(
                """
                UPDATE operations
                SET lease_expires_at=?
                WHERE id=? AND status='running' AND lease_owner=? AND lease_expires_at>?
                """,
                (now + lease_seconds, operation_id, worker_id, now),
            )
        return cursor.rowcount == 1
