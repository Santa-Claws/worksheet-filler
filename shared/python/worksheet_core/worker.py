from __future__ import annotations

from collections.abc import Callable
import logging
import math
import threading

from .operations import Operation, OperationQueue


logger = logging.getLogger(__name__)


class OperationRunner:
    """Run one handler synchronously while a daemon renews its lease.

    Use one runner and a unique worker_id per execution loop; run_once is not
    reentrant. Cooperative handlers may capture ``lease_lost`` when invoked and
    stop browser actions when it is set. They should also check the queue's
    owns_operation before side effects: a heartbeat cannot interrupt Python or
    fence an already in-flight external action. Each claim gets a fresh event.
    """

    def __init__(
        self,
        queue: OperationQueue,
        *,
        worker_id: str,
        lease_seconds: int,
        handler: Callable[[Operation], None],
        heartbeat_interval: float | None = None,
    ) -> None:
        self.queue = queue
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.handler = handler
        self.heartbeat_interval = lease_seconds / 3 if heartbeat_interval is None else heartbeat_interval
        if not worker_id or not math.isfinite(lease_seconds) or lease_seconds <= 0:
            raise ValueError("worker_id and a positive lease duration are required")
        if not math.isfinite(self.heartbeat_interval) or not 0 < self.heartbeat_interval < lease_seconds:
            raise ValueError("heartbeat_interval must be positive, finite and shorter than the lease")
        self.lease_lost = threading.Event()
        self._heartbeat_thread: threading.Thread | None = None

    def _renew_lease(
        self, operation: Operation, stopped: threading.Event, lease_lost: threading.Event,
    ) -> None:
        while not stopped.wait(self.heartbeat_interval):
            try:
                owned = self.queue.heartbeat(operation.id, self.worker_id, lease_seconds=self.lease_seconds)
            except Exception:
                owned = False
            if not owned:
                lease_lost.set()
                logger.warning("operation lease lost operation_id=%s", operation.id)
                return

    def run_once(self) -> bool:
        # A blocked renewal may outlive bounded cleanup. Never reuse its owner
        # for another attempt until that thread has actually exited.
        if self._heartbeat_thread is not None and self._heartbeat_thread.is_alive():
            return False
        operation = self.queue.claim_next(self.worker_id, lease_seconds=self.lease_seconds)
        if operation is None:
            return False
        stopped = threading.Event()
        self.lease_lost = lease_lost = threading.Event()
        heartbeat = threading.Thread(
            target=self._renew_lease, args=(operation, stopped, lease_lost),
            name=f"operation-heartbeat-{operation.id}", daemon=True,
        )
        self._heartbeat_thread = heartbeat
        heartbeat.start()
        failed = False
        try:
            try:
                self.handler(operation)
            except Exception:
                failed = True
                # Provider exceptions and tracebacks can contain full document
                # payloads or credentials. Persist only a generic safe detail.
                logger.error(
                    "operation failed operation_id=%s job_id=%s kind=%s attempt=%s",
                    operation.id,
                    operation.job_id,
                    operation.kind,
                    operation.attempt,
                )
        finally:
            stopped.set()
            heartbeat.join(timeout=1)
            if heartbeat.is_alive():
                lease_lost.set()
        if not lease_lost.is_set():
            if failed:
                self.queue.fail(operation.id, self.worker_id, "Operation handler failed")
            else:
                self.queue.complete(operation.id, self.worker_id)
        return True
