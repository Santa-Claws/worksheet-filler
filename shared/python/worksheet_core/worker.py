from __future__ import annotations

from collections.abc import Callable
import logging

from .operations import Operation, OperationQueue


logger = logging.getLogger(__name__)


class OperationRunner:
    """Claims one operation at a time and records a terminal outcome durably."""

    def __init__(
        self,
        queue: OperationQueue,
        *,
        worker_id: str,
        lease_seconds: int,
        handler: Callable[[Operation], None],
    ) -> None:
        self.queue = queue
        self.worker_id = worker_id
        self.lease_seconds = lease_seconds
        self.handler = handler

    def run_once(self) -> bool:
        operation = self.queue.claim_next(self.worker_id, lease_seconds=self.lease_seconds)
        if operation is None:
            return False
        try:
            self.handler(operation)
        except Exception as exc:
            logger.exception(
                "operation failed operation_id=%s job_id=%s kind=%s attempt=%s",
                operation.id,
                operation.job_id,
                operation.kind,
                operation.attempt,
            )
            self.queue.fail(operation.id, self.worker_id, f"{type(exc).__name__}: {exc}")
        else:
            self.queue.complete(operation.id, self.worker_id)
        return True
