from __future__ import annotations

from pathlib import Path
import threading
import time
import sqlite3
import pytest

from worksheet_core.operations import Operation, OperationQueue
from worksheet_core.worker import OperationRunner


def test_runner_renews_lease_through_hours_of_handler_work(tmp_path: Path) -> None:
    now = [100]
    renewed = threading.Event()

    class ObservableQueue(OperationQueue):
        def heartbeat(self, *args, **kwargs):
            result = super().heartbeat(*args, **kwargs)
            renewed.set()
            return result

    queue = ObservableQueue(tmp_path / "worksheet.db", clock=lambda: now[0])
    competitor = OperationQueue(queue.database_path, clock=lambda: now[0])
    operation_id = queue.enqueue("job-long", "write")
    failures = []

    def handle(operation: Operation) -> None:
        try:
            for _ in range(24):
                # Two hours of logical work, crossing eight original leases.
                now[0] += 300
                renewed.clear()
                assert renewed.wait(2), "heartbeat did not run while handler was active"
                assert competitor.claim_next("worker-b", lease_seconds=900) is None
                assert queue.owns_operation(operation.id, "worker-a")
        except Exception as exc:
            failures.append(exc)
            raise

    runner = OperationRunner(
        queue, worker_id="worker-a", lease_seconds=900, handler=handle,
        heartbeat_interval=0.01,
    )
    assert runner.run_once() is True
    assert failures == []
    assert queue.status(operation_id) == "completed"


def test_runner_completes_claimed_operation_once(tmp_path: Path) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-1", "analyze")
    handled: list[Operation] = []
    runner = OperationRunner(queue, worker_id="worker-a", lease_seconds=30, handler=handled.append)

    assert runner.run_once() is True
    assert [operation.id for operation in handled] == [operation_id]
    assert queue.status(operation_id) == "completed"
    assert runner.run_once() is False


@pytest.mark.parametrize("loss", ["reclaimed", "rejected", "database_error"])
def test_runner_fails_closed_when_heartbeat_loses_ownership(tmp_path: Path, loss: str, caplog) -> None:
    now = [100]
    terminal_calls = []
    observed_loss = threading.Event()

    class LosingQueue(OperationQueue):
        def heartbeat(self, *args, **kwargs):
            if loss == "database_error":
                raise RuntimeError("sensitive provider payload")
            if loss == "reclaimed":
                now[0] = 130
                assert self.claim_next("worker-b", lease_seconds=30) is not None
            return False

        def complete(self, *args, **kwargs):
            terminal_calls.append("complete")
            return super().complete(*args, **kwargs)

        def fail(self, *args, **kwargs):
            terminal_calls.append("fail")
            return super().fail(*args, **kwargs)

    queue = LosingQueue(tmp_path / "worksheet.db", clock=lambda: now[0])
    operation_id = queue.enqueue("job-1", "write")

    def handle(_: Operation) -> None:
        if runner.lease_lost.wait(2):
            observed_loss.set()
        raise RuntimeError("handler stopped after loss")

    runner = OperationRunner(
        queue, worker_id="worker-a", lease_seconds=30, handler=handle,
        heartbeat_interval=0.001,
    )
    assert runner.run_once() is True
    assert observed_loss.is_set()
    assert terminal_calls == []
    assert queue.status(operation_id) == "running"
    assert "sensitive provider payload" not in caplog.text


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


def test_runner_never_logs_or_persists_handler_exception_payload(tmp_path: Path, caplog) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    operation_id = queue.enqueue("job-secret", "write")

    def fail(_: Operation) -> None:
        raise RuntimeError("document content and provider token SHOULD_NOT_LEAK")

    runner = OperationRunner(queue, worker_id="worker-a", lease_seconds=30, handler=fail)
    assert runner.run_once()
    with sqlite3.connect(queue.database_path) as db:
        detail = db.execute("SELECT error_detail FROM operations WHERE id=?", (operation_id,)).fetchone()[0]
    assert "SHOULD_NOT_LEAK" not in caplog.text
    assert "SHOULD_NOT_LEAK" not in detail
    assert detail == "Operation handler failed"


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf"), 30])
def test_runner_rejects_unsafe_heartbeat_intervals(tmp_path: Path, interval: float) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db")
    with pytest.raises(ValueError):
        OperationRunner(queue, worker_id="worker-a", lease_seconds=30, handler=lambda _: None,
                        heartbeat_interval=interval)


@pytest.mark.parametrize("interrupt", [False, True])
def test_runner_stops_heartbeat_without_waiting_for_interval(tmp_path: Path, interrupt: bool) -> None:
    queue = OperationQueue(tmp_path / "worksheet.db", clock=lambda: 100)
    queue.enqueue("job-1", "write")
    threads = []

    def handle(_: Operation) -> None:
        threads.extend(t for t in threading.enumerate() if t.name == "operation-heartbeat-1")
        if interrupt:
            raise KeyboardInterrupt()

    runner = OperationRunner(queue, worker_id="worker-a", lease_seconds=30, handler=handle)
    started = time.monotonic()
    if interrupt:
        with pytest.raises(KeyboardInterrupt):
            runner.run_once()
    else:
        assert runner.run_once()
    assert time.monotonic() - started < 2
    assert threads and all(not t.is_alive() for t in threads)


def test_runner_bounds_cleanup_and_fails_closed_if_heartbeat_is_stuck(tmp_path: Path) -> None:
    now = [100]
    entered = threading.Event()
    release = threading.Event()
    threads = []

    class BlockedQueue(OperationQueue):
        def heartbeat(self, *args, **kwargs):
            threads.append(threading.current_thread())
            entered.set()
            release.wait(10)
            return super().heartbeat(*args, **kwargs)

    queue = BlockedQueue(tmp_path / "worksheet.db", clock=lambda: now[0])
    operation_id = queue.enqueue("job-1", "write")
    runner = OperationRunner(
        queue, worker_id="worker-a", lease_seconds=30,
        handler=lambda _: entered.wait(2), heartbeat_interval=0.001,
    )
    try:
        started = time.monotonic()
        assert runner.run_once()
        assert time.monotonic() - started < 3
        assert entered.is_set()
        assert runner.lease_lost.is_set()
        assert queue.status(operation_id) == "running"
        assert all(t.daemon for t in threads)
        now[0] = 130
        # A stranded heartbeat must not renew a new attempt with the same owner.
        assert runner.run_once() is False
    finally:
        release.set()
        for thread in threads:
            thread.join(2)
    assert all(not t.is_alive() for t in threads)
