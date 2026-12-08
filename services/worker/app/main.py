"""Bounded, restart-safe document worker."""
from __future__ import annotations

import os
import signal
import socket
import time
from pathlib import Path

from worksheet_core.document_operations import DocumentOperationHandler
from worksheet_core.llm import configured_provider_from_environment
from worksheet_core.operations import OperationQueue
from worksheet_core.worker import OperationRunner

running = True


def _stop(*_: object) -> None:
    global running
    running = False


def main() -> None:
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    data_dir = Path(os.getenv("APP_DATA_DIR", "/data"))
    queue = OperationQueue(data_dir / "worksheet.db")
    runner = OperationRunner(
        queue,
        worker_id=f"{socket.gethostname()}:{os.getpid()}",
        lease_seconds=int(os.getenv("WORKER_LEASE_SECONDS", "30")),
        handler=DocumentOperationHandler(data_dir, provider=configured_provider_from_environment()),
    )
    interval = float(os.getenv("WORKER_POLL_SECONDS", "2"))
    while running:
        if not runner.run_once():
            time.sleep(interval)


if __name__ == "__main__":
    main()
