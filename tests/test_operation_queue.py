from __future__ import annotations

from pathlib import Path
import sqlite3
import pytest

from worksheet_core.operations import OperationQueue


@pytest.mark.parametrize("action", ["heartbeat", "complete", "fail"])
def test_expired_owner_cannot_mutate_operation(tmp_path: Path, action: str) -> None:
    now = [100]
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: now[0])
    operation_id = queue.enqueue("job-1", "write")
    queue.claim_next("worker-a", lease_seconds=30)
    now[0] = 130

    if action == "heartbeat":
        changed = queue.heartbeat(operation_id, "worker-a", lease_seconds=30)
    elif action == "complete":
        changed = queue.complete(operation_id, "worker-a")
    else:
        changed = queue.fail(operation_id, "worker-a", "failure")

    assert changed is False
    reclaimed = queue.claim_next("worker-b", lease_seconds=30)
    assert reclaimed is not None
    assert reclaimed.id == operation_id


def test_operation_is_claimed_only_once(tmp_path: Path) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-1", "analyze", {"ocr_enabled": False})

    first = queue.claim_next("worker-a", lease_seconds=30)
    second = queue.claim_next("worker-b", lease_seconds=30)

    assert first is not None
    assert first.id == operation_id
    assert first.payload == {"ocr_enabled": False}
    assert second is None


def test_ownership_query_requires_live_lease_and_matching_owner(tmp_path: Path) -> None:
    now = [100]
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: now[0])
    operation_id = queue.enqueue("job-1", "write")
    assert queue.owns_operation(operation_id, "worker-a") is False
    assert queue.owns_operation(999, "worker-a") is False
    queue.claim_next("worker-a", lease_seconds=30)
    assert queue.owns_operation(operation_id, "worker-a") is True
    assert queue.owns_operation(operation_id, "worker-b") is False
    now[0] = 130
    assert queue.owns_operation(operation_id, "worker-a") is False
    queue.claim_next("worker-b", lease_seconds=30)
    assert queue.owns_operation(operation_id, "worker-a") is False
    assert queue.owns_operation(operation_id, "worker-b") is True
    assert queue.complete(operation_id, "worker-b") is True
    assert queue.owns_operation(operation_id, "worker-b") is False


def test_expired_operation_lease_can_be_reclaimed(tmp_path: Path) -> None:
    now = 100
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: now)
    operation_id = queue.enqueue("job-1", "analyze")
    assert queue.claim_next("worker-a", lease_seconds=30) is not None

    reclaimed = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 131).claim_next("worker-b", lease_seconds=30)

    assert reclaimed is not None
    assert reclaimed.id == operation_id
    assert reclaimed.attempt == 2
    assert reclaimed.lease_owner == "worker-b"


def test_only_claim_owner_can_complete_operation(tmp_path: Path) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-1", "analyze")
    assert queue.claim_next("worker-a", lease_seconds=30) is not None

    assert queue.complete(operation_id, "worker-b") is False
    assert queue.complete(operation_id, "worker-a") is True
    assert queue.claim_next("worker-c", lease_seconds=30) is None


def test_claim_owner_can_renew_a_lease(tmp_path: Path) -> None:
    now = [100]
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: now[0])
    queue.enqueue("job-1", "analyze")
    assert queue.claim_next("worker-a", lease_seconds=30) is not None

    now[0] = 120
    assert queue.heartbeat(1, "worker-a", lease_seconds=30) is True
    now[0] = 131

    assert queue.claim_next("worker-b", lease_seconds=30) is None


def test_enqueue_deduplicates_active_job_operation(tmp_path: Path) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)

    first = queue.enqueue("job-1", "analyze")
    second = queue.enqueue("job-1", "analyze")

    assert second == first
    assert queue.claim_next("worker-a", lease_seconds=30).id == first
    assert queue.claim_next("worker-b", lease_seconds=30) is None


def test_queue_migrates_existing_operations_schema(tmp_path: Path) -> None:
    database = tmp_path / "worksheet.db"
    with sqlite3.connect(database) as db:
        db.execute(
            """
            CREATE TABLE operations (
                id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT NOT NULL, kind TEXT NOT NULL,
                payload_json TEXT NOT NULL DEFAULT '{}', status TEXT NOT NULL DEFAULT 'queued',
                attempt INTEGER NOT NULL DEFAULT 0, lease_owner TEXT, lease_expires_at INTEGER,
                created_at INTEGER NOT NULL, completed_at INTEGER
            )
            """
        )
    queue = OperationQueue(database, clock=lambda: 100)
    operation_id = queue.enqueue("job-1", "analyze")
    assert queue.claim_next("worker-a", lease_seconds=30) is not None

    assert queue.fail(operation_id, "worker-a", "synthetic failure") is True
    assert queue.status(operation_id) == "failed"


def test_queue_closes_connections_after_each_call(tmp_path: Path, monkeypatch) -> None:
    connections = []
    connect = sqlite3.connect

    def track(*args, **kwargs):
        connection = connect(*args, **kwargs)
        connections.append(connection)
        return connection

    monkeypatch.setattr(sqlite3, "connect", track)
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-1", "write")
    queue.claim_next("worker-a", lease_seconds=30)
    queue.heartbeat(operation_id, "worker-a", lease_seconds=30)
    queue.owns_operation(operation_id, "worker-a")
    queue.status(operation_id)
    queue.complete(operation_id, "worker-a")
    for connection in connections:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            connection.execute("SELECT 1")
