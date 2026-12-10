"""Bounded, restart-safe document worker."""
from __future__ import annotations

import os
import signal
import socket
import time
from pathlib import Path

from worksheet_core.document_operations import DocumentOperationHandler
from worksheet_core.file_jobs import FileJobStore
from worksheet_core.file_operations import FileOperationHandler
from worksheet_core.llm import configured_provider_from_environment
from worksheet_core.operations import OperationQueue
from worksheet_core.worker import OperationRunner
from worksheet_core.writing import BrowserWritingHandler, WritingStore


def dispatch_handlers(document_handler, writing_handler, file_handler=None):
    def dispatch(operation):
        if operation.kind.startswith('file_') and file_handler is not None:
            return file_handler(operation)
        handler = writing_handler if operation.kind == 'browser_write' else document_handler
        return handler(operation)
    return dispatch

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
        handler=dispatch_handlers(
            DocumentOperationHandler(data_dir, provider=configured_provider_from_environment()),
            BrowserWritingHandler(WritingStore(data_dir / 'worksheet.db'), queue=queue,
                                  writer_url=os.getenv('BROWSER_WRITER_BASE_URL', 'http://127.0.0.1:3100')),
            FileOperationHandler(FileJobStore(data_dir)),
        ),
    )
    interval = float(os.getenv("WORKER_POLL_SECONDS", "2"))
    while running:
        if not runner.run_once():
            time.sleep(interval)


if __name__ == "__main__":
    main()
