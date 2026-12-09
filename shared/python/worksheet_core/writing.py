"""Durable, fail-closed single-answer browser orchestration.

Document text and approved answers are private database material, never status data.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from .states import JobState, transition

ANCHOR = '[Answer Here]'
SAFE_NODE_FAILURE_CODES = frozenset({
    'EDITOR_AUTOCORRECT', 'EDITOR_FOCUS_LOST', 'SOURCE_CHANGED', 'EXPORT_FAILED',
    'TARGET_MISMATCH', 'ANCHOR_COUNT_MISMATCH', 'PRE_REPLACEMENT_FAILED', 'REPLACEMENT_FAILED', 'PREFLIGHT_FAILED',
})


def _digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _after_txt(before, answer):
    # Only newly inserted answer tabs have Google's TXT export representation.
    # Do not normalize tabs or whitespace in the imported baseline itself.
    return before.replace(ANCHOR, answer.replace('\t', '        '), 1)


def _literal_docx_text(source):
    from docx import Document
    from docx.text.paragraph import Paragraph

    def paragraphs(container):
        for block in container.iter_inner_content():
            if isinstance(block, Paragraph):
                yield block.text
            else:
                seen_cells = set()
                for row in block.rows:
                    for cell in row.cells:
                        # Merged cell positions can alias a single XML cell.
                        if cell._tc in seen_cells:
                            continue
                        seen_cells.add(cell._tc)
                        yield from paragraphs(cell)

    return '\n'.join(paragraphs(Document(source)))


class WritingStore:
    def __init__(self, database_path: str | Path):
        self.database_path = Path(database_path)
        with self._connect() as db:
            db.executescript('''
                CREATE TABLE IF NOT EXISTS browser_writes (
                    job_id TEXT PRIMARY KEY REFERENCES jobs(id), operation_id INTEGER,
                    payload_json TEXT NOT NULL, status TEXT NOT NULL,
                    expected_text TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
                    error_code TEXT, started_at REAL, updated_at REAL NOT NULL,
                    finished_at REAL
                );
                CREATE TABLE IF NOT EXISTS browser_write_entries (
                    job_id TEXT NOT NULL REFERENCES browser_writes(job_id),
                    sequence INTEGER NOT NULL, slot_id TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending', task_id TEXT,
                    before_sha256 TEXT, after_sha256 TEXT, verified_at REAL,
                    task_started_at REAL,
                    PRIMARY KEY(job_id, sequence)
                );
                CREATE TABLE IF NOT EXISTS browser_writing_claim (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1), job_id TEXT NOT NULL UNIQUE
                );
            ''')

    @contextmanager
    def _connect(self):
        db = sqlite3.connect(self.database_path, timeout=5)
        try:
            db.row_factory = sqlite3.Row
            db.execute('PRAGMA journal_mode=WAL')
            db.execute('PRAGMA foreign_keys=ON')
            db.execute('PRAGMA busy_timeout=5000')
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def _event(db, job_id, target, detail):
        old = db.execute('SELECT status FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
        if old != target:
            transition(JobState(old), JobState(target))
        db.execute('UPDATE jobs SET status=? WHERE id=?', (target, job_id))
        db.execute('INSERT INTO job_events(job_id,old_status,new_status,detail,created_at) VALUES(?,?,?,?,?)',
                   (job_id, old, target, detail, int(time.time())))

    @staticmethod
    def _claim(db, job_id, document_id):
        global_claim = db.execute('SELECT job_id FROM browser_writing_claim').fetchone()
        legacy = db.execute('SELECT job_id FROM automatic_write_claims').fetchall()
        if (global_claim and global_claim[0] != job_id) or any(row[0] != job_id for row in legacy):
            raise ValueError('browser writing is busy')
        db.execute('INSERT OR IGNORE INTO browser_writing_claim VALUES(1,?)', (job_id,))
        db.execute('INSERT OR IGNORE INTO automatic_write_claims VALUES(?,?)', (document_id, job_id))

    def enqueue(self, job_id, payload):
        if not isinstance(payload, dict) or not re.fullmatch('[a-f0-9]{64}', payload.get('sourceTextSha256', '')):
            raise ValueError('an exact source text baseline is required')
        entries = payload.get('entries', [])
        if not entries or len(entries) > 100 or not isinstance(payload.get('settings'), dict):
            raise ValueError('invalid writing payload')
        slots = set()
        for n, entry in enumerate(entries, 1):
            if (type(entry.get('sequence')) is not int or entry['sequence'] != n or
                    not isinstance(entry.get('slot_id'), str) or not entry['slot_id'] or entry['slot_id'] in slots or
                    entry.get('anchor') != ANCHOR or not isinstance(entry.get('answer'), str) or
                    not entry['answer'].strip() or len(entry['answer']) > 10000 or ANCHOR in entry['answer']):
                raise ValueError('invalid writing entry')
            slots.add(entry['slot_id'])
        # Only persist the required private contract; sourceContext is not needed.
        payload = {k: payload[k] for k in ('targetUrl', 'sourceTextSha256', 'entries', 'settings')}
        now = time.time()
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            job = db.execute('SELECT * FROM jobs WHERE id=?', (job_id,)).fetchone()
            if (not job or job['status'] not in ('APPROVED', 'DOCX_READY') or job['auto_apply_started'] or
                    db.execute('SELECT 1 FROM browser_writes WHERE job_id=?', (job_id,)).fetchone()):
                raise ValueError('job is not available for writing')
            if payload['targetUrl'] != f"https://docs.google.com/document/d/{job['target_document_id']}/edit":
                raise ValueError('target does not match imported document')
            if payload['sourceTextSha256'] != job['source_text_sha256']:
                raise ValueError('baseline does not match imported document')
            self._claim(db, job_id, job['target_document_id'])
            op = db.execute("INSERT INTO operations(job_id,kind,payload_json,status,created_at) VALUES(?,'browser_write','{}','queued',?)", (job_id, int(now))).lastrowid
            db.execute('INSERT INTO browser_writes(job_id,operation_id,payload_json,status,updated_at) VALUES(?,?,?,?,?)',
                       (job_id, op, json.dumps(payload), 'queued', now))
            db.executemany('INSERT INTO browser_write_entries(job_id,sequence,slot_id) VALUES(?,?,?)',
                           [(job_id, e['sequence'], e['slot_id']) for e in entries])
            db.execute('UPDATE jobs SET auto_apply_started=1 WHERE id=?', (job_id,))
            self._event(db, job_id, 'BROWSER_WRITING', 'durable browser writing queued')
        return self.status(job_id)

    def cancel(self, job_id):
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT status FROM browser_writes WHERE job_id=?', (job_id,)).fetchone()
            if not row or row['status'] not in ('queued', 'running'):
                raise ValueError('writing is not cancellable')
            db.execute('UPDATE browser_writes SET cancel_requested=1,updated_at=? WHERE job_id=?', (time.time(), job_id))
        return self.status(job_id)

    def resume(self, job_id):
        with self._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute('SELECT * FROM browser_writes WHERE job_id=?', (job_id,)).fetchone()
            if not row or row['status'] not in ('paused', 'cancelled'):
                raise ValueError('writing is not resumable')
            if db.execute("SELECT 1 FROM operations WHERE job_id=? AND kind='browser_write' AND status IN ('queued','running')", (job_id,)).fetchone():
                raise ValueError('previous writing operation has not stopped')
            document_id = db.execute('SELECT target_document_id FROM jobs WHERE id=?', (job_id,)).fetchone()[0]
            self._claim(db, job_id, document_id)
            op = db.execute("INSERT INTO operations(job_id,kind,payload_json,status,created_at) VALUES(?,'browser_write','{}','queued',?)", (job_id, int(time.time()))).lastrowid
            db.execute("UPDATE browser_writes SET operation_id=?,status='queued',cancel_requested=0,error_code=NULL,finished_at=NULL,updated_at=? WHERE job_id=?", (op, time.time(), job_id))
            self._event(db, job_id, 'BROWSER_WRITING', 'durable browser writing resume inspection queued')
        return self.status(job_id)

    def status(self, job_id):
        with self._connect() as db:
            row = db.execute('SELECT * FROM browser_writes WHERE job_id=?', (job_id,)).fetchone()
            if row is None:
                return None
            entries = [dict(e) for e in db.execute('SELECT sequence,slot_id,status FROM browser_write_entries WHERE job_id=? ORDER BY sequence', (job_id,))]
        done = sum(e['status'] == 'verified' for e in entries)
        elapsed = int(1000 * max(0, (row['finished_at'] or time.time()) - row['started_at'])) if row['started_at'] else 0
        return dict(status=row['status'], operation_id=row['operation_id'], completed=done, total=len(entries),
                    current_sequence=next((e['sequence'] for e in entries if e['status'] != 'verified'), None),
                    entries=entries, cancel_requested=bool(row['cancel_requested']), error_code=row['error_code'],
                    elapsed_ms=elapsed, estimated_remaining_ms=int(elapsed / done * (len(entries)-done)) if done else None,
                    settings=json.loads(row['payload_json'])['settings'])


class BrowserWritingHandler:
    def __init__(self, store, *, queue=None, request=None, poll_interval=0.1, writer_url=None, max_task_seconds=None, document_export=None):
        from .operations import OperationQueue
        self.store = store if isinstance(store, WritingStore) else WritingStore(store)
        self.queue = queue or OperationQueue(self.store.database_path)
        self.request = request or self._http_request
        self.document_export = document_export or self._http_document_export
        self.poll_interval = poll_interval
        self.writer_url = writer_url or os.getenv('BROWSER_WRITER_BASE_URL', 'http://127.0.0.1:3100')
        cap = os.getenv('BROWSER_WRITING_MAX_TASK_SECONDS', '14400') if max_task_seconds is None else max_task_seconds
        try:
            self.max_task_seconds = float(cap)
        except (ValueError, TypeError):
            raise ValueError('max_task_seconds must be finite and between 0 and 86400 seconds') from None
        if isinstance(cap, bool) or not math.isfinite(self.max_task_seconds) or not 0 < self.max_task_seconds <= 86400:
            raise ValueError('max_task_seconds must be finite and between 0 and 86400 seconds')

    def _http_request(self, path, payload):
        import httpx
        response = httpx.post(self.writer_url.rstrip('/') + path, json=payload,
                              timeout=30 if path == '/browser/text' else 15)
        response.raise_for_status()
        return response.json()

    def _http_document_export(self):
        import httpx
        response = httpx.get(self.writer_url.rstrip('/') + '/browser/current-document.docx', timeout=60)
        response.raise_for_status()
        return (response.content, response.headers.get('x-google-doc-document-id', ''),
                response.headers.get('x-google-doc-source-sha256', ''))

    def _verify_structured(self, operation, payload, sequence, expected_after):
        from io import BytesIO
        if not self._owned(operation):
            raise _LostLease()
        try:
            exported, document_id, source_sha = self.document_export()
            if not self._owned(operation):
                raise _LostLease()
            target_id = payload['targetUrl'].split('/d/')[1].split('/')[0]
            # Validate the paired TXT channel before opening any exported DOCX.
            if document_id != target_id or source_sha != _digest(expected_after):
                raise _StructuredVerificationFailed()
            with self.store._connect() as db:
                source_path = db.execute('SELECT source_path FROM jobs WHERE id=?', (operation.job_id,)).fetchone()[0]
            literal = _literal_docx_text(source_path)
            if literal.count(ANCHOR) != len(payload['entries']):
                raise _StructuredVerificationFailed()
            for entry in payload['entries'][:sequence]:
                literal = literal.replace(ANCHOR, entry['answer'], 1)
            if _literal_docx_text(BytesIO(exported)) != literal:
                raise _StructuredVerificationFailed()
        except _LostLease:
            raise
        except Exception:
            if not self._owned(operation):
                raise _LostLease() from None
            raise _StructuredVerificationFailed() from None

    def _owned(self, operation):
        check = getattr(self.queue, 'is_owned', None) or getattr(self.queue, 'owns_operation', None)
        if check:
            return check(operation.id, operation.lease_owner)
        with self.store._connect() as db:
            return db.execute("SELECT 1 FROM operations WHERE id=? AND status='running' AND lease_owner=? AND lease_expires_at>?",
                              (operation.id, operation.lease_owner, int(time.time()))).fetchone() is not None

    def _rpc(self, operation, path, payload):
        if not self._owned(operation):
            raise _LostLease()
        try:
            result = self.request(path, payload)
        except Exception:
            # Transport failure may race lease loss; stop/cancel rather than
            # writing a paused state over the successor's operation.
            if not self._owned(operation):
                raise _LostLease() from None
            raise
        if not self._owned(operation):
            raise _LostLease()
        return result

    def _read(self, operation, payload):
        result = self._rpc(operation, '/browser/text', {'targetUrl': payload['targetUrl']})
        text = result.get('text')
        document_id = payload['targetUrl'].split('/d/')[1].split('/')[0]
        if (not isinstance(text, str) or result.get('sha256') != _digest(text) or
                result.get('documentId') != document_id):
            raise ValueError('invalid snapshot')
        return text

    def _fence(self, db, operation):
        # Check under BEGIN IMMEDIATE, so a successor cannot reclaim between
        # the ownership check and this transaction's durable checkpoint.
        clock = getattr(self.queue, 'clock', time.time)
        owned = db.execute("SELECT 1 FROM operations WHERE id=? AND status='running' AND lease_owner=? AND lease_expires_at>?",
                           (operation.id, operation.lease_owner, int(clock()))).fetchone()
        return owned is not None

    def _finish(self, operation, status, code=None, release=True):
        job = operation.job_id
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._fence(db, operation):
                return
            db.execute('UPDATE browser_writes SET status=?,error_code=?,updated_at=?,finished_at=? WHERE job_id=?',
                       (status, code, time.time(), time.time(), job))
            if status == 'paused':
                db.execute("UPDATE browser_write_entries SET status='uncertain' WHERE job_id=? AND status='writing'", (job,))
            target = {'completed': 'COMPLETED', 'paused': 'NEEDS_TARGET_REVIEW', 'cancelled': 'CANCELLED'}[status]
            self.store._event(db, job, target, 'durable browser writing ' + status + (f' [{code}]' if code else ''))
            if release:
                db.execute('DELETE FROM automatic_write_claims WHERE job_id=?', (job,))
                db.execute('DELETE FROM browser_writing_claim WHERE job_id=?', (job,))

    def _checkpoint(self, operation, sequence, before, after):
        if not self._owned(operation):
            raise _LostLease()
        with self.store._connect() as db:
            payload = json.loads(db.execute('SELECT payload_json FROM browser_writes WHERE job_id=?', (operation.job_id,)).fetchone()[0])
        if '\t' in payload['entries'][sequence - 1]['answer']:
            self._verify_structured(operation, payload, sequence, after)
        with self.store._connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not self._fence(db, operation):
                raise _LostLease()
            db.execute("UPDATE browser_write_entries SET status='verified',before_sha256=?,after_sha256=?,verified_at=? WHERE job_id=? AND sequence=?",
                       (_digest(before), _digest(after), time.time(), operation.job_id, sequence))
            db.execute('UPDATE browser_writes SET expected_text=?,updated_at=? WHERE job_id=?', (after, time.time(), operation.job_id))
            self.store._event(db, operation.job_id, 'BROWSER_WRITING', f'automatic replacement entry {sequence} verified')

    def _task_status(self, operation, task_id):
        try:
            return self._rpc(operation, '/browser/tasks/status', {'taskId': task_id})
        except Exception as exc:
            if getattr(exc, 'status_code', None) == 404 or getattr(getattr(exc, 'response', None), 'status_code', None) == 404:
                return None
            raise

    def _cancel_requested(self, job_id):
        with self.store._connect() as db:
            return bool(db.execute('SELECT cancel_requested FROM browser_writes WHERE job_id=?', (job_id,)).fetchone()[0])

    def _between_answers(self, operation, sequence, settings):
        delay = settings.get('interAnswerDelayMs', 0) / 1000
        if sequence <= 1 or not delay:
            return True
        with self.store._connect() as db:
            previous = db.execute(
                "SELECT verified_at FROM browser_write_entries WHERE job_id=? AND sequence=? AND status='verified'",
                (operation.job_id, sequence - 1),
            ).fetchone()
        if not previous or previous['verified_at'] is None:
            raise ValueError('previous answer is not verified')
        # Persisted verification time avoids repeating elapsed delay on recovery;
        # monotonic waiting prevents a clock adjustment extending this pause.
        remaining = min(delay, max(0, previous['verified_at'] + delay - time.time()))
        deadline = time.monotonic() + remaining
        while True:
            if not self._owned(operation):
                raise _LostLease()
            if self._cancel_requested(operation.job_id):
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0.000001:
                return True
            time.sleep(min(0.1, remaining))

    def _wait(self, operation, task_id):
        with self.store._connect() as db:
            saved = db.execute('SELECT sequence,task_started_at FROM browser_write_entries WHERE job_id=? AND task_id=?', (operation.job_id, task_id)).fetchone()
            payload = json.loads(db.execute('SELECT payload_json FROM browser_writes WHERE job_id=?', (operation.job_id,)).fetchone()[0])
        entry = payload['entries'][saved['sequence'] - 1]
        settings = payload['settings']
        # A whole job has no fixed deadline. A single stale task does.
        budget = min(self.max_task_seconds, max(120, len(entry['answer']) * (float(settings.get('maxDelayMs', 250)) / 1000 + 1) + 120))
        deadline = (saved['task_started_at'] or time.time()) + budget
        cancelling = False
        expired = False
        cancel_deadline = None
        while True:
            result = self._task_status(operation, task_id)
            if result is None or result.get('status') in ('completed', 'failed', 'cancelled'):
                if expired:
                    raise _TaskDeadline()
                return result
            if result.get('status') != 'running' or (cancel_deadline and time.time() > cancel_deadline):
                raise ValueError('task did not settle')
            expired = expired or time.time() >= deadline
            if not cancelling and (self._cancel_requested(operation.job_id) or expired):
                self._rpc(operation, '/browser/tasks/cancel', {'taskId': task_id})
                cancelling = True
                cancel_deadline = time.time() + 45
            time.sleep(self.poll_interval)

    def __call__(self, operation):
        task_id = None
        try:
            if operation.kind != 'browser_write':
                raise ValueError('unsupported writing operation')
            if not self._owned(operation):
                raise _LostLease()
            with self.store._connect() as db:
                db.execute('BEGIN IMMEDIATE')
                if not self._fence(db, operation):
                    raise _LostLease()
                row = db.execute('SELECT * FROM browser_writes WHERE job_id=?', (operation.job_id,)).fetchone()
                if not row or row['operation_id'] != operation.id or row['status'] == 'completed':
                    return
                payload = json.loads(row['payload_json'])
                db.execute("UPDATE browser_writes SET status='running', started_at=COALESCE(started_at,?),finished_at=NULL WHERE job_id=?", (time.time(), operation.job_id))
            expected = row['expected_text']
            if expected is None:
                expected = self._read(operation, payload)
                if _digest(expected) != payload['sourceTextSha256'] or expected.count(ANCHOR) != len(payload['entries']):
                    self._finish(operation, 'paused', 'DOCUMENT_CONFLICT')
                    return
                with self.store._connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if not self._fence(db, operation):
                        raise _LostLease()
                    db.execute('UPDATE browser_writes SET expected_text=? WHERE job_id=?', (expected, operation.job_id))
            all_already_verified = True
            for entry in payload['entries']:
                with self.store._connect() as db:
                    saved = db.execute('SELECT * FROM browser_write_entries WHERE job_id=? AND sequence=?', (operation.job_id, entry['sequence'])).fetchone()
                if saved['status'] == 'verified':
                    continue
                all_already_verified = False
                before = expected
                after = _after_txt(before, entry['answer'])
                if saved['task_id']:
                    task_id = saved['task_id']
                    # A persisted ID must be settled before snapshot/retry, even if
                    # the original POST response was lost before reaching Python.
                    self._wait(operation, task_id)
                    actual = self._read(operation, payload)
                    if actual == after:
                        self._checkpoint(operation, entry['sequence'], before, after)
                        expected = after
                        task_id = None
                        continue
                else:
                    actual = self._read(operation, payload)
                if actual != before:
                    self._finish(operation, 'paused', 'DOCUMENT_CONFLICT')
                    return
                if self._cancel_requested(operation.job_id):
                    self._finish(operation, 'cancelled')
                    return
                if not self._between_answers(operation, entry['sequence'], payload['settings']):
                    self._finish(operation, 'cancelled')
                    return
                if entry['sequence'] > 1 and payload['settings'].get('interAnswerDelayMs', 0):
                    # A collaborator may have edited during the pause.
                    if self._read(operation, payload) != before:
                        self._finish(operation, 'paused', 'DOCUMENT_CONFLICT')
                        return
                import uuid
                task_id = str(uuid.uuid4())
                with self.store._connect() as db:
                    db.execute('BEGIN IMMEDIATE')
                    if not self._fence(db, operation):
                        raise _LostLease()
                    db.execute("UPDATE browser_write_entries SET status='writing',task_id=?,before_sha256=?,after_sha256=?,task_started_at=? WHERE job_id=? AND sequence=?",
                               (task_id, _digest(before), _digest(after), time.time(), operation.job_id, entry['sequence']))
                self._rpc(operation, '/browser/tasks', dict(taskId=task_id, targetUrl=payload['targetUrl'],
                          entries=[dict(entry, sequence=1)], sourceTextSha256=_digest(before),
                          expectedAnchorCount=before.count(ANCHOR), settings=payload['settings']))
                result = self._wait(operation, task_id)
                if self._cancel_requested(operation.job_id):
                    actual = self._read(operation, payload)
                    if actual == after:
                        self._checkpoint(operation, entry['sequence'], before, after)
                    with self.store._connect() as db:
                        db.execute('BEGIN IMMEDIATE')
                        if not self._fence(db, operation):
                            raise _LostLease()
                        db.execute("UPDATE browser_write_entries SET status='uncertain' WHERE job_id=? AND sequence=? AND status!='verified'", (operation.job_id, entry['sequence']))
                    self._finish(operation, 'cancelled')
                    return
                tab_answer = '\t' in entry['answer']
                verification_ok = (result and (
                    (result.get('verified') is False and result.get('text_verified') is True and
                     result.get('requires_structured_verification') is True) if tab_answer else
                    (result.get('verified') is True and result.get('requires_structured_verification') in (None, False))))
                if not (result and result.get('status') == 'completed' and verification_ok and
                        result.get('completed_sequences') == [1] and type(result['completed_sequences'][0]) is int):
                    code = result.get('error_code') if result and result.get('status') == 'failed' else None
                    safe_code = code if isinstance(code, str) and code in SAFE_NODE_FAILURE_CODES else 'UNVERIFIED_RESULT'
                    self._finish(operation, 'paused', safe_code, release=False)
                    return
                self._checkpoint(operation, entry['sequence'], before, after)
                expected = after
                task_id = None
            if all_already_verified:
                if self._read(operation, payload) != expected:
                    self._finish(operation, 'paused', 'DOCUMENT_CONFLICT')
                    return
                if any('\t' in entry['answer'] for entry in payload['entries']):
                    self._verify_structured(operation, payload, len(payload['entries']), expected)
            self._finish(operation, 'completed')
        except _LostLease:
            if task_id:
                try:
                    self.request('/browser/tasks/cancel', {'taskId': task_id})
                except Exception:
                    pass
            # Do not change state owned by the successor or issue any more RPCs.
        except _StructuredVerificationFailed:
            self._finish(operation, 'paused', 'STRUCTURED_VERIFICATION_FAILED', release=False)
        except _TaskDeadline:
            self._finish(operation, 'paused', 'TASK_DEADLINE')
        except Exception:
            # Never allow browser errors containing document text into runner logs.
            self._finish(operation, 'paused', 'BROWSER_UNCERTAIN', release=False)


class _StructuredVerificationFailed(Exception):
    pass


class _TaskDeadline(Exception):
    pass


class _LostLease(Exception):
    pass
