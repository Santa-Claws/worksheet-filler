import hashlib
import json
import sqlite3
from collections.abc import Callable

import pytest

from app.main import JobStore
from worksheet_core.operations import OperationQueue

TEXT = 'Question\n[Answer Here]\nWhy\n[Answer Here]\n'

def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def setup_store(tmp_path):
    from worksheet_core.writing import WritingStore
    jobs = JobStore(tmp_path)
    job = jobs.create_job(tmp_path / 'not-opened.docx')
    with jobs.connect() as db:
        db.execute("UPDATE jobs SET status='APPROVED', target_document_id='example', source_text_sha256=? WHERE id=?", (digest(TEXT), job))
    payload = {'targetUrl': 'https://docs.google.com/document/d/example/edit', 'sourceTextSha256': digest(TEXT),
               'settings': {'mode': 'normal'}, 'entries': [{'sequence': n, 'slot_id': str(n), 'anchor': '[Answer Here]', 'answer': answer} for n, answer in enumerate(['First secret', 'Second secret'], 1)]}
    return jobs, WritingStore(jobs.db_path), job, payload


class MissingTask(Exception):
    status_code = 404


class Browser:
    def __init__(self, text=TEXT):
        self.text = text
        self.tasks = {}
        self.calls = []
        self.on_status: Callable[[], None] | None = None
        self.running = False

    def __call__(self, path, payload):
        self.calls.append((path, payload))
        if path == '/browser/text':
            return {'documentId': 'example', 'text': self.text, 'sha256': digest(self.text)}
        task = payload['taskId']
        if path == '/browser/tasks':
            assert task not in self.tasks
            assert payload['sourceTextSha256'] == digest(self.text)
            assert payload['expectedAnchorCount'] == self.text.count('[Answer Here]')
            assert payload['entries'][0]['sequence'] == 1
            self.tasks[task] = payload
            return {'task_id': task, 'status': 'running'}
        if task not in self.tasks:
            raise MissingTask()
        if path.endswith('/cancel'):
            self.tasks[task]['cancelled'] = True
            return {'status': 'cancelled'}
        if self.on_status:
            self.on_status()
        item = self.tasks[task]
        if item.get('cancelled'):
            return {'status': 'cancelled', 'verified': False}
        if self.running:
            return {'status': 'running'}
        if not item.get('done'):
            self.text = self.text.replace('[Answer Here]', item['entries'][0]['answer'], 1)
            item['done'] = True
        return {'status': 'completed', 'verified': True, 'completed_sequences': [1]}


def run(store, job, browser, **handler_options):
    from worksheet_core.writing import BrowserWritingHandler
    queue = OperationQueue(store.database_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    handler = BrowserWritingHandler(store, queue=queue, request=browser, poll_interval=0, **handler_options)
    handler(operation)
    queue.complete(operation.id, 'writer')
    return operation


def test_verified_progress_worker_without_dashboard(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    observed = []
    browser.on_status = lambda: observed.append(store.status(job)['completed'])
    run(store, job, browser)
    assert observed == [0, 1]
    assert store.status(job)['status'] == 'completed'
    assert store.status(job)['completed'] == 2
    assert jobs.get(job)['status'] == 'COMPLETED'
    assert browser.text == TEXT.replace('[Answer Here]', 'First secret', 1).replace('[Answer Here]', 'Second secret', 1)
    with jobs.connect() as db:
        entries = db.execute('SELECT * FROM browser_write_entries').fetchall()
        assert all(e['verified_at'] and e['before_sha256'] and e['after_sha256'] for e in entries)
        assert db.execute('SELECT count(*) FROM automatic_write_claims').fetchone()[0] == 0


@pytest.mark.parametrize('outcome', ['before', 'after', 'divergent', 'running'])
def test_interruption_reconciles_without_duplicate_writes(tmp_path, outcome):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    original = browser.__call__
    class Crash(BaseException):
        pass
    def crash(path, data):
        result = original(path, data)
        if path == '/browser/tasks':
            raise Crash()
        return result
    from worksheet_core.writing import BrowserWritingHandler
    queue = OperationQueue(jobs.db_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    with pytest.raises(Crash):
        BrowserWritingHandler(store, queue=queue, request=crash, poll_interval=0)(operation)
    task_id = next(iter(browser.tasks))
    if outcome == 'after':
        browser.text = TEXT.replace('[Answer Here]', 'First secret', 1)
        browser.tasks.clear()  # Node restart forgot the task.
    elif outcome == 'before':
        browser.tasks.clear()
    elif outcome == 'divergent':
        browser.text = TEXT.replace('[Answer Here]', 'First sec', 1)
        browser.tasks.clear()
    with jobs.connect() as db:
        db.execute('UPDATE operations SET lease_expires_at=0 WHERE id=?', (operation.id,))
    reopened = type(store)(jobs.db_path)
    run(reopened, job, browser)
    starts = [data for path, data in browser.calls if path == '/browser/tasks']
    if outcome == 'divergent':
        assert reopened.status(job)['status'] == 'paused'
        assert reopened.status(job)['error_code'] == 'DOCUMENT_CONFLICT'
        assert len(starts) == 1
    else:
        assert reopened.status(job)['status'] == 'completed'
        assert len(starts) == (3 if outcome == 'before' else 2)
        if outcome == 'running':
            assert sum(data['taskId'] == task_id for data in starts) == 1
        assert browser.text == TEXT.replace('[Answer Here]', 'First secret', 1).replace('[Answer Here]', 'Second secret', 1)


def test_cancel_mid_typing_waits_terminal_and_resumes_by_inspection(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    browser.running = True
    browser.on_status = lambda: store.cancel(job)
    run(store, job, browser)
    assert store.status(job)['status'] == 'cancelled'
    assert store.status(job)['completed'] == 0
    assert any(path.endswith('/cancel') for path, _ in browser.calls)
    with jobs.connect() as db:
        assert db.execute('SELECT count(*) FROM browser_writing_claim').fetchone()[0] == 0
    browser.on_status = None
    browser.running = False
    store.resume(job)
    run(store, job, browser)
    assert store.status(job)['status'] == 'completed'


def test_cancel_queued_never_starts_a_task(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    assert store.cancel(job)['cancel_requested'] is True
    browser = Browser()
    run(store, job, browser)
    assert store.status(job)['status'] == 'cancelled'
    assert not any(path == '/browser/tasks' for path, _ in browser.calls)


def test_cancel_rpc_failure_retains_browser_claim(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    browser.running = True
    browser.on_status = lambda: store.cancel(job)
    def request(path, data):
        if path.endswith('/cancel'):
            raise RuntimeError('SENSITIVE text')
        return browser(path, data)
    run(store, job, request)
    status = store.status(job)
    assert status['status'] == 'paused'
    assert 'SENSITIVE' not in json.dumps(status)
    with jobs.connect() as db:
        assert db.execute('SELECT count(*) FROM browser_writing_claim').fetchone()[0] == 1


@pytest.mark.parametrize('raise_after_loss', [False, True])
def test_lost_lease_cancels_without_further_commands_or_checkpoint(tmp_path, raise_after_loss):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    def request(path, data):
        result = browser(path, data)
        if path == '/browser/tasks':
            with jobs.connect() as db:
                db.execute("UPDATE operations SET lease_owner='successor'")
            if raise_after_loss:
                raise RuntimeError('uncertain transport')
        return result
    run(store, job, request)
    paths = [path for path, _ in browser.calls]
    assert paths[-1] == '/browser/tasks/cancel'
    assert '/browser/tasks/status' not in paths
    assert store.status(job)['completed'] == 0
    assert store.status(job)['status'] == 'running'


def test_stale_running_task_deadline_cancels_and_pauses(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    browser.running = True
    from worksheet_core.writing import BrowserWritingHandler
    queue = OperationQueue(jobs.db_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    def request(path, data):
        result = browser(path, data)
        if path == '/browser/tasks':
            with jobs.connect() as db:
                db.execute('UPDATE browser_write_entries SET task_started_at=1 WHERE task_id=?', (data['taskId'],))
        return result
    BrowserWritingHandler(store, queue=queue, request=request, poll_interval=0, max_task_seconds=1)(operation)
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['error_code'] == 'TASK_DEADLINE'
    assert any(path.endswith('/cancel') for path, _ in browser.calls)


def test_worker_dispatch_preserves_document_handler():
    import importlib.util
    from pathlib import Path
    from types import SimpleNamespace
    path = Path(__file__).parents[1] / 'services/worker/app/main.py'
    spec = importlib.util.spec_from_file_location('writing_worker_main', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    calls = []
    dispatch = module.dispatch_handlers(lambda op: calls.append('document'), lambda op: calls.append('browser'))
    dispatch(SimpleNamespace(kind='generate'))
    dispatch(SimpleNamespace(kind='browser_write'))
    assert calls == ['document', 'browser']


def test_lost_lease_during_snapshot_never_records_conflict(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    def request(path, data):
        with jobs.connect() as db:
            db.execute("UPDATE operations SET lease_owner='new-owner'")
        return {'documentId': 'example', 'text': 'collaborator edit', 'sha256': digest('collaborator edit')}
    run(store, job, request)
    assert store.status(job)['status'] == 'running'
    assert jobs.get(job)['status'] == 'BROWSER_WRITING'


def test_uncertain_rpc_marks_entry_uncertain_and_keeps_claim(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    def request(path, data):
        result = browser(path, data)
        if path == '/browser/tasks':
            raise RuntimeError('private answer')
        return result
    run(store, job, request)
    assert store.status(job)['entries'][0]['status'] == 'uncertain'
    store.resume(job)
    run(store, job, browser)
    assert store.status(job)['status'] == 'completed'
    assert len([p for p, _ in browser.calls if p == '/browser/tasks']) == 2


@pytest.mark.parametrize('terminal', [None, {'status': 'completed', 'verified': True, 'completed_sequences': [True]}, {'status': 'completed', 'verified': False, 'completed_sequences': [1]}])
def test_unverified_node_result_never_checkpoints(tmp_path, terminal):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    def request(path, data):
        if path.endswith('/status'):
            if terminal is None:
                raise MissingTask()
            return terminal
        return browser(path, data)
    run(store, job, request)
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['completed'] == 0


def test_last_checkpoint_reclaim_checks_document_before_completing(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    from worksheet_core.writing import BrowserWritingHandler
    queue = OperationQueue(jobs.db_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    browser = Browser()
    handler = BrowserWritingHandler(store, queue=queue, request=browser, poll_interval=0)
    class Crash(BaseException):
        pass
    def crash(*args, **kwargs):
        raise Crash()
    handler._finish = crash
    with pytest.raises(Crash):
        handler(operation)
    assert store.status(job)['completed'] == 2
    browser.text += 'collaborator change'
    with jobs.connect() as db:
        db.execute('UPDATE operations SET lease_expires_at=0')
    run(store, job, browser)
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['error_code'] == 'DOCUMENT_CONFLICT'


def test_cancelled_partial_text_resume_fails_closed(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    browser.running = True
    def partial():
        browser.text = TEXT.replace('[Answer Here]', 'First sec', 1)
        store.cancel(job)
    browser.on_status = partial
    run(store, job, browser)
    assert store.status(job)['status'] == 'cancelled'
    browser.on_status = None
    browser.running = False
    store.resume(job)
    run(store, job, browser)
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['error_code'] == 'DOCUMENT_CONFLICT'
    assert len([p for p, _ in browser.calls if p == '/browser/tasks']) == 1


def test_expired_but_terminal_old_task_can_be_reconciled(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    browser.running = True
    browser.on_status = lambda: store.cancel(job)
    run(store, job, browser)
    with jobs.connect() as db:
        db.execute('UPDATE browser_write_entries SET task_started_at=1 WHERE task_id IS NOT NULL')
    browser.on_status = None
    browser.running = False
    store.resume(job)
    run(store, job, browser)
    assert store.status(job)['status'] == 'completed'


def test_exception_after_lease_loss_cannot_pause_successor(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    def request(path, data):
        with jobs.connect() as db:
            db.execute("UPDATE operations SET lease_owner='new-owner'")
        raise RuntimeError('transport failed')
    run(store, job, request)
    assert store.status(job)['status'] == 'running'
    assert jobs.get(job)['status'] == 'BROWSER_WRITING'


def test_transport_has_bounded_per_rpc_timeouts_and_existing_writer_url(tmp_path, monkeypatch):
    from worksheet_core.writing import BrowserWritingHandler
    jobs, store, job, payload = setup_store(tmp_path)
    monkeypatch.setenv('BROWSER_WRITER_BASE_URL', 'http://local-writer:3100')
    calls = []
    class Response:
        def raise_for_status(self):
            pass
        def json(self):
            return {'ok': True}
    def post(url, *, json, timeout):
        calls.append((url, timeout))
        return Response()
    monkeypatch.setattr('httpx.post', post)
    handler = BrowserWritingHandler(store)
    assert handler._http_request('/browser/text', {}) == {'ok': True}
    handler._http_request('/browser/tasks/status', {})
    assert calls == [('http://local-writer:3100/browser/text', 30), ('http://local-writer:3100/browser/tasks/status', 15)]


def test_enqueue_atomic_private_exclusive_persistent(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    status = store.enqueue(job, payload)
    assert status['status'] == 'queued'
    assert status['total'] == 2 and status['completed'] == 0
    assert 'secret' not in json.dumps(status)
    with pytest.raises(ValueError):
        store.enqueue(job, payload)
    other = jobs.create_job(tmp_path / 'unused.docx')
    with jobs.connect() as db:
        db.execute("UPDATE jobs SET status='APPROVED', target_document_id='example' WHERE id=?", (other,))
    with pytest.raises(ValueError):
        store.enqueue(other, payload)
    assert jobs.get(other)['status'] == 'APPROVED'
    with jobs.connect() as db:
        assert db.execute("SELECT count(*) FROM operations WHERE kind='browser_write'").fetchone()[0] == 1
    assert type(store)(jobs.db_path).status(job) == status


def test_store_connections_close_and_transactions_rollback(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    with store._connect() as connection:
        connection.execute('SELECT 1')
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        connection.execute('SELECT 1')
    with pytest.raises(RuntimeError):
        with store._connect() as connection:
            connection.execute("UPDATE jobs SET status='FAILED' WHERE id=?", (job,))
            raise RuntimeError('rollback')
    with pytest.raises(sqlite3.ProgrammingError, match='closed'):
        connection.execute('SELECT 1')
    assert jobs.get(job)['status'] == 'APPROVED'
    assert store.enqueue(job, payload)['status'] == 'queued'


@pytest.mark.parametrize('interrupt', [None, 'cancel', 'lease_loss'])
def test_inter_answer_delay_is_responsive_and_never_precedes_first_answer(tmp_path, monkeypatch, interrupt):
    import time
    from types import SimpleNamespace
    from worksheet_core import writing
    jobs, store, job, payload = setup_store(tmp_path)
    payload['settings']['interAnswerDelayMs'] = 500
    store.enqueue(job, payload)
    now = [time.time()]
    sleeps, starts = [], []
    browser = Browser()

    def sleep(seconds):
        sleeps.append((seconds, store.status(job)['completed']))
        now[0] += seconds
        if interrupt == 'cancel':
            store.cancel(job)
        elif interrupt == 'lease_loss':
            with jobs.connect() as db:
                db.execute("UPDATE operations SET lease_owner='successor'")

    def request(path, data):
        if path == '/browser/tasks':
            starts.append(now[0])
        return browser(path, data)

    monkeypatch.setattr(writing, 'time', SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], sleep=sleep))
    run(store, job, request)
    assert sleeps
    assert all(0 < seconds <= 0.1 and completed == 1 for seconds, completed in sleeps)
    if interrupt:
        assert len(starts) == 1
        assert len(sleeps) == 1
        assert store.status(job)['status'] == ('cancelled' if interrupt == 'cancel' else 'running')
    else:
        assert len(starts) == 2
        assert starts[1] - starts[0] == pytest.approx(0.5, abs=0.000001)
        assert store.status(job)['status'] == 'completed'


@pytest.mark.parametrize('old,target', [('COMPLETED', 'BROWSER_WRITING'), ('CANCELLED', 'COMPLETED'), ('APPROVED', 'COMPLETED')])
def test_writing_events_reject_illegal_state_changes_atomically(tmp_path, old, target):
    jobs, store, job, payload = setup_store(tmp_path)
    with jobs.connect() as db:
        db.execute('UPDATE jobs SET status=? WHERE id=?', (old, job))
        count = db.execute('SELECT count(*) FROM job_events').fetchone()[0]
    with pytest.raises(ValueError, match='illegal job transition'):
        with store._connect() as db:
            store._event(db, job, target, 'invalid change')
    assert jobs.get(job)['status'] == old
    with jobs.connect() as db:
        assert db.execute('SELECT count(*) FROM job_events').fetchone()[0] == count


def test_state_graph_allows_inspected_cancelled_resume_and_checkpoint_notes(tmp_path):
    from worksheet_core.states import JobState, transition
    assert transition(JobState.CANCELLED, JobState.BROWSER_WRITING) == JobState.BROWSER_WRITING
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    with store._connect() as db:
        store._event(db, job, 'BROWSER_WRITING', 'checkpoint note')
    assert jobs.get(job)['status'] == 'BROWSER_WRITING'


@pytest.mark.parametrize('cap', [0, -1, float('nan'), float('inf'), 'invalid', 86401, True])
def test_task_budget_rejects_invalid_or_unbounded_caps(tmp_path, cap):
    from worksheet_core.writing import BrowserWritingHandler
    jobs, store, job, payload = setup_store(tmp_path)
    with pytest.raises(ValueError):
        BrowserWritingHandler(store, max_task_seconds=cap)


def test_task_budget_default_and_environment_override(tmp_path, monkeypatch):
    from worksheet_core.writing import BrowserWritingHandler
    jobs, store, job, payload = setup_store(tmp_path)
    monkeypatch.delenv('BROWSER_WRITING_MAX_TASK_SECONDS', raising=False)
    assert BrowserWritingHandler(store).max_task_seconds == 14400
    monkeypatch.setenv('BROWSER_WRITING_MAX_TASK_SECONDS', '21600')
    assert BrowserWritingHandler(store).max_task_seconds == 21600
    assert BrowserWritingHandler(store, max_task_seconds=120).max_task_seconds == 120
    monkeypatch.setenv('BROWSER_WRITING_MAX_TASK_SECONDS', 'nan')
    with pytest.raises(ValueError):
        BrowserWritingHandler(store)


def test_default_budget_allows_ten_thousand_slow_characters(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from worksheet_core import writing
    jobs, store, job, payload = setup_store(tmp_path)
    payload['entries'][0]['answer'] = 'x' * 10000
    payload['settings']['maxDelayMs'] = 1000
    store.enqueue(job, payload)
    now = [1000]
    delayed = []
    browser = Browser()

    def request(path, data):
        if path.endswith('/status') and not delayed:
            delayed.append(True)
            now[0] += 10001
            return {'status': 'running'}
        return browser(path, data)

    monkeypatch.setattr(writing, 'time', SimpleNamespace(time=lambda: now[0], sleep=lambda _: None))
    run(store, job, request)
    assert store.status(job)['status'] == 'completed'
    assert not any(path.endswith('/cancel') for path, _ in browser.calls)


def test_cancel_checkpoint_cannot_change_entries_after_lease_loss(tmp_path):
    from worksheet_core.writing import BrowserWritingHandler
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    queue = OperationQueue(jobs.db_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    browser = Browser()
    browser.running = True

    def cancel_partial():
        browser.text = TEXT.replace('[Answer Here]', 'First sec', 1)
        store.cancel(job)

    browser.on_status = cancel_partial

    class LosingHandler(BrowserWritingHandler):
        reads = 0

        def _read(self, *args):
            text = super()._read(*args)
            self.reads += 1
            if self.reads == 3:
                with jobs.connect() as db:
                    db.execute("UPDATE operations SET lease_owner='successor'")
            return text

    LosingHandler(store, queue=queue, request=browser, poll_interval=0)(operation)
    assert store.status(job)['status'] == 'running'
    assert store.status(job)['entries'][0]['status'] == 'writing'
    assert jobs.get(job)['status'] == 'BROWSER_WRITING'


def test_reclaim_does_not_repeat_elapsed_inter_answer_delay(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from worksheet_core import writing
    jobs, store, job, payload = setup_store(tmp_path)
    payload['settings']['interAnswerDelayMs'] = 500
    store.enqueue(job, payload)
    queue = OperationQueue(jobs.db_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    browser = Browser()
    now, sleeps = [1000], []
    monkeypatch.setattr(writing, 'time', SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0], sleep=sleeps.append))

    class Crash(BaseException):
        pass

    class CrashingHandler(writing.BrowserWritingHandler):
        def _checkpoint(self, *args):
            super()._checkpoint(*args)
            raise Crash()

    with pytest.raises(Crash):
        CrashingHandler(store, queue=queue, request=browser)(operation)
    now[0] += 1
    with jobs.connect() as db:
        db.execute('UPDATE operations SET lease_expires_at=0')
    run(store, job, browser)
    assert store.status(job)['status'] == 'completed'
    assert sleeps == []
    assert len([p for p, _ in browser.calls if p == '/browser/tasks']) == 2


def test_partial_cancel_can_resume_after_exact_checkpoint_restoration(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    browser.running = True

    def partial():
        browser.text = TEXT.replace('[Answer Here]', 'First sec', 1)
        store.cancel(job)

    browser.on_status = partial
    run(store, job, browser)
    browser.on_status = None
    browser.running = False
    store.resume(job)
    run(store, job, browser)
    assert store.status(job)['error_code'] == 'DOCUMENT_CONFLICT'
    browser.text = TEXT  # Explicit operator restoration, never automatic rollback.
    store.resume(job)
    run(store, job, browser)
    assert store.status(job)['status'] == 'completed'


def test_cancel_settle_deadline_retains_claim_when_node_keeps_running(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from worksheet_core import writing
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    browser.running = True
    browser.on_status = lambda: store.cancel(job)
    now, cancelled = [1000], []

    def request(path, data):
        if path.endswith('/cancel'):
            cancelled.append(True)
            return {'status': 'running'}
        if path.endswith('/status') and cancelled:
            now[0] += 46
            return {'status': 'running'}
        return browser(path, data)

    monkeypatch.setattr(writing, 'time', SimpleNamespace(time=lambda: now[0], sleep=lambda _: None))
    run(store, job, request)
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['error_code'] == 'BROWSER_UNCERTAIN'
    with store._connect() as db:
        assert db.execute('SELECT job_id FROM browser_writing_claim').fetchone()[0] == job


def docx_bytes(text):
    from io import BytesIO
    from docx import Document
    doc = Document()
    for paragraph in text.split('\n'):
        doc.add_paragraph(paragraph)
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


class TabBrowser(Browser):
    def __call__(self, path, data):
        if path.endswith('/status') and data['taskId'] in self.tasks:
            item = self.tasks[data['taskId']]
            answer = item['entries'][0]['answer']
            if '\t' in answer:
                self.calls.append((path, data))
                if not item.get('done'):
                    self.text = self.text.replace('[Answer Here]', answer.replace('\t', '        '), 1)
                    item['done'] = True
                return {'status': 'completed', 'verified': False, 'text_verified': True,
                        'requires_structured_verification': True, 'completed_sequences': [1]}
        return super().__call__(path, data)


def setup_tab_store(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    (tmp_path / 'not-opened.docx').write_bytes(docx_bytes(TEXT))
    payload['entries'][0]['answer'] = 'First\tsecret\nnext line'
    store.enqueue(job, payload)
    return jobs, store, job, payload


@pytest.mark.parametrize('literal_tab', [True, False])
def test_tab_two_phase_distinguishes_tab_from_eight_spaces(tmp_path, literal_tab):
    jobs, store, job, payload = setup_tab_store(tmp_path)
    browser = TabBrowser()
    answer = payload['entries'][0]['answer']
    expected_literal = TEXT.replace('[Answer Here]', answer, 1)
    exports = []
    def export():
        assert store.status(job)['completed'] == 0
        exports.append(True)
        actual_literal = expected_literal if literal_tab else expected_literal.replace('\t', '        ')
        return docx_bytes(actual_literal), 'example', digest(browser.text)
    run(store, job, browser, document_export=export)
    assert exports == [True]
    status = store.status(job)
    assert status['status'] == ('completed' if literal_tab else 'paused')
    assert status['completed'] == (2 if literal_tab else 0)
    if literal_tab:
        assert browser.text == expected_literal.replace('\t', '        ').replace('[Answer Here]', 'Second secret', 1)
        with jobs.connect() as db:
            saved = db.execute('SELECT payload_json,expected_text FROM browser_writes WHERE job_id=?', (job,)).fetchone()
        assert json.loads(saved['payload_json'])['entries'][0]['answer'] == answer
        assert saved['expected_text'] == browser.text
    else:
        assert status['error_code'] == 'STRUCTURED_VERIFICATION_FAILED'
        assert len([path for path, _ in browser.calls if path == '/browser/tasks']) == 1


def nested_docx_bytes(answer=None, outside_change=False):
    from io import BytesIO
    from docx import Document
    doc = Document()
    doc.add_paragraph('  leading\tunchanged  ')
    doc.add_paragraph('')
    table = doc.add_table(rows=1, cols=2)
    cell = table.cell(0, 0)
    cell.paragraphs[0].text = '[Answer Here]' if answer is None else answer
    inner = cell.add_table(rows=1, cols=1)
    inner.cell(0, 0).paragraphs[0].text = ' nested\ttext  ' + ('changed' if outside_change else '')
    table.cell(0, 1).paragraphs[0].text = 'end cell'
    doc.add_paragraph('after table')
    stream = BytesIO()
    doc.save(stream)
    return stream.getvalue()


def test_literal_docx_order_preserves_nested_tables_empty_paragraphs_and_whitespace():
    from io import BytesIO
    from worksheet_core.writing import _literal_docx_text
    assert _literal_docx_text(BytesIO(nested_docx_bytes())) == (
        '  leading\tunchanged  \n\n[Answer Here]\n nested\ttext  \n\nend cell\nafter table')


@pytest.mark.parametrize('outside_change', [False, True])
def test_tab_verification_checks_complete_nested_document(tmp_path, outside_change):
    jobs, store, job, payload = setup_store(tmp_path)
    baseline = '  leading\tunchanged  \n\n[Answer Here]\n nested\ttext  \n\nend cell\nafter table'
    (tmp_path / 'not-opened.docx').write_bytes(nested_docx_bytes())
    with jobs.connect() as db:
        db.execute('UPDATE jobs SET source_text_sha256=? WHERE id=?', (digest(baseline), job))
    payload['sourceTextSha256'] = digest(baseline)
    payload['entries'] = [dict(payload['entries'][0], answer='literal\ttab\nnew paragraph')]
    store.enqueue(job, payload)
    browser = TabBrowser(baseline)
    def export():
        return nested_docx_bytes(payload['entries'][0]['answer'], outside_change), 'example', digest(browser.text)
    run(store, job, browser, document_export=export)
    assert store.status(job)['status'] == ('paused' if outside_change else 'completed')
    assert store.status(job)['completed'] == (0 if outside_change else 1)


@pytest.mark.parametrize('literal_tab', [True, False])
def test_tab_recovery_after_node_restart_requires_docx_before_checkpoint(tmp_path, literal_tab):
    from worksheet_core.writing import BrowserWritingHandler
    jobs, store, job, payload = setup_tab_store(tmp_path)
    browser = TabBrowser()
    queue = OperationQueue(jobs.db_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    class Crash(BaseException):
        pass
    def crash(path, data):
        result = browser(path, data)
        if path.endswith('/status'):
            raise Crash()
        return result
    with pytest.raises(Crash):
        BrowserWritingHandler(store, queue=queue, request=crash, poll_interval=0)(operation)
    browser.tasks.clear()
    with jobs.connect() as db:
        db.execute('UPDATE operations SET lease_expires_at=0 WHERE id=?', (operation.id,))
    literal = TEXT.replace('[Answer Here]', payload['entries'][0]['answer'], 1)
    calls = []
    def export():
        calls.append(True)
        return docx_bytes(literal if literal_tab else literal.replace('\t', '        ')), 'example', digest(browser.text)
    run(store, job, browser, document_export=export)
    assert calls == [True]
    assert store.status(job)['status'] == ('completed' if literal_tab else 'paused')
    assert len([p for p, _ in browser.calls if p == '/browser/tasks']) == (2 if literal_tab else 1)

@pytest.mark.parametrize('invalid', ['identity', 'digest', 'export_error', 'docx', 'outside_change'])
def test_tab_structured_verification_fails_closed_on_export_mismatch(tmp_path, monkeypatch, invalid):
    from worksheet_core import writing
    jobs, store, job, payload = setup_tab_store(tmp_path)
    browser = TabBrowser()
    literal = TEXT.replace('[Answer Here]', payload['entries'][0]['answer'], 1)
    reads = []
    original = writing._literal_docx_text
    def read(source):
        reads.append(True)
        return original(source)
    monkeypatch.setattr(writing, '_literal_docx_text', read)
    def export():
        if invalid == 'export_error':
            raise RuntimeError('private answer/document body')
        content = b'not a zip' if invalid == 'docx' else docx_bytes(literal + ('outside edit' if invalid == 'outside_change' else ''))
        return content, ('wrong' if invalid == 'identity' else 'example'), (digest(TEXT) if invalid == 'digest' else digest(browser.text))
    run(store, job, browser, document_export=export)
    status = store.status(job)
    assert status['status'] == 'paused' and status['completed'] == 0
    assert status['error_code'] == 'STRUCTURED_VERIFICATION_FAILED'
    assert 'private answer' not in json.dumps(status)
    if invalid in ('identity', 'digest', 'export_error'):
        assert reads == []
    with store._connect() as db:
        assert db.execute('SELECT job_id FROM browser_writing_claim').fetchone()[0] == job


@pytest.mark.parametrize('change', [dict(verified=True), dict(text_verified=False), dict(requires_structured_verification=False), dict(completed_sequences=[True]), dict(completed_sequences=[1, 2])])
def test_tab_malformed_node_completion_cannot_trigger_docx_or_checkpoint(tmp_path, change):
    jobs, store, job, payload = setup_tab_store(tmp_path)
    browser = TabBrowser()
    exports = []
    def request(path, data):
        result = browser(path, data)
        if path.endswith('/status'):
            result.update(change)
        return result
    run(store, job, request, document_export=lambda: exports.append(True))
    assert exports == []
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['completed'] == 0
    assert store.status(job)['error_code'] == 'UNVERIFIED_RESULT'


@pytest.mark.parametrize('code', ['EDITOR_AUTOCORRECT', 'EDITOR_FOCUS_LOST', 'SOURCE_CHANGED', 'EXPORT_FAILED',
                                  'TARGET_MISMATCH', 'ANCHOR_COUNT_MISMATCH', 'REPLACEMENT_FAILED',
                                  'PRE_REPLACEMENT_FAILED', 'PREFLIGHT_FAILED', 'secret document content', None])
def test_failed_node_receipt_propagates_only_exact_safe_codes(tmp_path, code):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    def request(path, data):
        result = browser(path, data)
        if path.endswith('/status'):
            return {'status': 'failed', 'verified': False, 'error_code': code, 'error': 'private answer'}
        return result
    run(store, job, request)
    status = store.status(job)
    assert status['status'] == 'paused' and status['completed'] == 0
    assert status['error_code'] == (code if code not in (None, 'secret document content') else 'UNVERIFIED_RESULT')
    assert 'private answer' not in json.dumps(status)


def test_non_tab_cannot_claim_structured_completion(tmp_path):
    jobs, store, job, payload = setup_store(tmp_path)
    store.enqueue(job, payload)
    browser = Browser()
    def request(path, data):
        result = browser(path, data)
        if path.endswith('/status'):
            result.update(text_verified=True, requires_structured_verification=True)
        return result
    run(store, job, request)
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['completed'] == 0
    assert store.status(job)['error_code'] == 'UNVERIFIED_RESULT'


def test_tab_default_export_uses_bounded_get_and_identity_headers(tmp_path, monkeypatch):
    from worksheet_core.writing import BrowserWritingHandler
    jobs, store, job, payload = setup_tab_store(tmp_path)
    body = docx_bytes('literal\ttab')
    class Response:
        content = body
        headers = {'x-google-doc-document-id': 'example', 'x-google-doc-source-sha256': digest(TEXT)}
        def raise_for_status(self):
            pass
    calls = []
    def get(url, *, timeout):
        calls.append((url, timeout))
        return Response()
    monkeypatch.setattr('httpx.get', get)
    handler = BrowserWritingHandler(store, writer_url='http://writer:3100/')
    assert handler.document_export() == (body, 'example', digest(TEXT))
    assert calls == [('http://writer:3100/browser/current-document.docx', 60)]


def test_tab_export_lease_loss_never_checkpoints_or_changes_successor_state(tmp_path):
    jobs, store, job, payload = setup_tab_store(tmp_path)
    browser = TabBrowser()
    def export():
        with jobs.connect() as db:
            db.execute("UPDATE operations SET lease_owner='successor'")
        return docx_bytes(TEXT.replace('[Answer Here]', payload['entries'][0]['answer'], 1)), 'example', digest(browser.text)
    run(store, job, browser, document_export=export)
    assert store.status(job)['status'] == 'running'
    assert store.status(job)['completed'] == 0
    assert browser.calls[-1][0] == '/browser/tasks/cancel'


def test_tab_all_verified_recovery_rechecks_literal_docx(tmp_path):
    from worksheet_core.writing import BrowserWritingHandler
    jobs, store, job, payload = setup_tab_store(tmp_path)
    browser = TabBrowser()
    queue = OperationQueue(jobs.db_path)
    operation = queue.claim_next('writer', lease_seconds=30)
    literal = TEXT.replace('[Answer Here]', payload['entries'][0]['answer'], 1)
    class Crash(BaseException):
        pass
    class Handler(BrowserWritingHandler):
        def _finish(self, *args, **kwargs):
            raise Crash()
    with pytest.raises(Crash):
        Handler(store, queue=queue, request=browser, poll_interval=0,
                document_export=lambda: (docx_bytes(literal), 'example', digest(browser.text)))(operation)
    assert store.status(job)['completed'] == 2
    with jobs.connect() as db:
        db.execute('UPDATE operations SET lease_expires_at=0')
    # TXT unchanged, but the tab was replaced by eight actual spaces.
    changed = literal.replace('\t', '        ').replace('[Answer Here]', 'Second secret', 1)
    run(store, job, browser, document_export=lambda: (docx_bytes(changed), 'example', digest(browser.text)))
    assert store.status(job)['status'] == 'paused'
    assert store.status(job)['error_code'] == 'STRUCTURED_VERIFICATION_FAILED'
