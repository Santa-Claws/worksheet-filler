from __future__ import annotations

from pathlib import Path

from worksheet_core.operations import Operation, OperationQueue
from worksheet_core.worker import OperationRunner


def test_runner_completes_claimed_operation_once(tmp_path: Path) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-1", "analyze")
    handled: list[Operation] = []
    runner = OperationRunner(queue, worker_id="worker-a", lease_seconds=30, handler=handled.append)

    assert runner.run_once() is True
    assert [operation.id for operation in handled] == [operation_id]
    assert queue.status(operation_id) == "completed"
    assert runner.run_once() is False


def test_runner_marks_handler_failures_without_releasing_completed_work(tmp_path: Path) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-1", "analyze")

    def fail(_: Operation) -> None:
        raise RuntimeError("test failure")

    runner = OperationRunner(queue, worker_id="worker-a", lease_seconds=30, handler=fail)

    assert runner.run_once() is True
    assert queue.status(operation_id) == "failed"
    assert queue.claim_next("worker-b", lease_seconds=30) is None


def test_runner_logs_operation_context_for_handler_failures(tmp_path: Path, caplog) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-logging", "generate")

    def fail(_: Operation) -> None:
        raise RuntimeError("provider rejected request")

    runner = OperationRunner(queue, worker_id="worker-a", lease_seconds=30, handler=fail)

    assert runner.run_once() is True

    assert f"operation_id={operation_id}" in caplog.text
    assert "job_id=job-logging" in caplog.text
    assert "kind=generate" in caplog.text
