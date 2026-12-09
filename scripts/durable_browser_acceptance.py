"""Opt-in live-browser acceptance using an OWNED disposable fixture only.

Uses real FastAPI/SQLite/worker/writer/Google Docs, but a deterministic local draft
provider (not a real model). Runtime documents/reports remain outside the repo.
"""
from __future__ import annotations

import concurrent.futures
from io import BytesIO
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import uuid

import httpx
from fastapi.testclient import TestClient
from docx import Document

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / 'services/api'), str(ROOT / 'shared/python')]
from app.main import create_app
from worksheet_core.document_operations import DocumentOperationHandler
from worksheet_core.operations import OperationQueue
from worksheet_core.worker import OperationRunner
from worksheet_core.writing import BrowserWritingHandler, WritingStore


class FixtureDrafts:
    def complete_json(self, messages):
        request = json.loads(messages[-1]['content'])
        return {'answers': [{'slot_id': slot['slot_id'], 'answer': 'Review this fixture answer.',
                             'confidence': 'medium', 'source_links': []}
                            for slot in request['answer_slots']]}


def run(manifest_path: Path):
    manifest = json.loads(manifest_path.read_text())
    if manifest.get('created_by_suite') is not True or not manifest.get('documentId'):
        raise ValueError('Only a suite-owned disposable fixture is allowed')
    target = manifest['targetUrl']
    if target != f"https://docs.google.com/document/d/{manifest['documentId']}/edit":
        raise ValueError('Fixture target mismatch')
    writer_url = os.environ.get('BROWSER_WRITER_BASE_URL', 'http://127.0.0.1:3100').rstrip('/')
    def writer(path, payload):
        response = httpx.post(writer_url + path, json=payload, timeout=30)
        response.raise_for_status()
        return response.json()
    before = writer('/browser/text', {'targetUrl': target})
    if before['text'] != manifest['source']:
        raise ValueError('Restore the owned disposable fixture before running acceptance')
    # Real import must use the selected suite-owned tab, never an arbitrary tab.
    def export():
        response = httpx.get(writer_url + '/browser/current-document.docx', timeout=180)
        response.raise_for_status()
        if response.headers['x-google-doc-document-id'] != manifest['documentId']:
            raise ValueError('Select the suite-owned fixture tab first')
        return response.content, manifest['documentId'], response.headers['x-google-doc-source-sha256']
    with tempfile.TemporaryDirectory(prefix='worksheet-live-', dir=os.environ.get('TMPDIR')) as scratch:
        root = Path(scratch)
        password = secrets.token_urlsafe(32)
        app = create_app(root, admin_password=password, writer_request=writer, writer_document_export=export)
        client = TestClient(app)
        assert client.post('/login', data={'password': password}, follow_redirects=False).status_code == 303
        imported = client.post('/api/jobs/import-current-google-doc')
        assert imported.status_code == 201, imported.status_code
        job = imported.json()['id']
        queue = OperationQueue(root / 'worksheet.db')
        document_handler = DocumentOperationHandler(root, provider=FixtureDrafts())
        writing = WritingStore(root / 'worksheet.db')
        writing_handler = BrowserWritingHandler(writing, queue=queue, request=writer, writer_url=writer_url)
        runner = OperationRunner(queue, worker_id='acceptance-' + str(uuid.uuid4()), lease_seconds=30,
                                 handler=lambda operation: (writing_handler if operation.kind == 'browser_write' else document_handler)(operation))
        assert runner.run_once()
        assert client.post(f'/api/jobs/{job}/generate', json={}).status_code == 202
        assert runner.run_once()
        current = client.get(f'/api/jobs/{job}').json()
        slots = current['analysis']['analysis']['answer_slots']
        assert len(slots) == 2
        punctuation = 'Keep "ASCII" and don\'t replace punctuation.' if os.getenv('E2E_LITERAL_QUOTES') == '1' else 'Preserve punctuation: ,;:?!'
        separator = ' ' if os.getenv('E2E_SKIP_TAB') == '1' else '\t'
        texts = ['Trial A grew 4 cm more. ' + punctuation, 'Café ✓\n水; e\u0301 and 👩\u200d🔬.' + separator + 'End.']
        reviewed = {slot['slot_id']: answer for slot, answer in zip(slots, texts)}
        assert client.post(f'/api/jobs/{job}/approve', json={'answers': reviewed}).status_code == 200
        external_edit = os.getenv('E2E_EXTERNAL_EDIT') == '1'
        if external_edit:
            edited = subprocess.run(['node', str(ROOT / 'scripts/durable_google_docs_fixture.mjs'),
                                     'external-edit', str(manifest_path)], capture_output=True, text=True, timeout=90)
            assert edited.returncode == 0, 'Owned fixture external-edit probe failed'
        settings = dict(mode='character_by_character', minDelayMs=15, maxDelayMs=15,
                        pauseIntensity=0, humanLike=False, interAnswerDelayMs=50, seed='durable-acceptance')
        accepted = client.post(f'/api/jobs/{job}/writing', json={'settings': settings})
        assert accepted.status_code == 202, accepted.status_code
        client.close()  # Execution must not depend on an open dashboard request.
        if external_edit:
            assert runner.run_once()
            stopped = writing.status(job)
            assert stopped['status'] == 'paused' and stopped['error_code'] == 'DOCUMENT_CONFLICT'
            assert stopped['completed'] == 0
            assert all(item['status'] == 'pending' for item in stopped['entries'])
            assert writer('/browser/text', {'targetUrl': target})['text'] == manifest['source'] + '\nExternally edited test note.'
            return {'status': 'passed', 'external_change_preserved': True, 'answers_written': 0, 'real_model_tested': False}
        partial = []; metrics = []
        cancel_resume = os.getenv('E2E_CANCEL_RESUME') == '1'
        cancelled = False
        started = time.monotonic()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(runner.run_once)
            deadline = time.monotonic() + 180
            while not future.done() and time.monotonic() < deadline:
                with app.state.store.connect() as db:
                    row = db.execute("SELECT task_id FROM browser_write_entries WHERE job_id=? AND status='writing'", (job,)).fetchone()
                if row and row[0]:
                    try:
                        status = writer('/browser/tasks/status', {'taskId': row[0]})
                    except httpx.HTTPStatusError as exc:
                        # The durable handle is persisted before POST /tasks.
                        # Observation may race that intentional write-ahead step.
                        if exc.response.status_code != 404:
                            raise
                        time.sleep(.05)
                        continue
                    progress = status.get('progress', {})
                    sent = progress.get('characters_sent', 0); total = progress.get('characters_total', 0)
                    if 0 < sent < total:
                        partial.append(sent)
                        if cancel_resume and not cancelled:
                            with TestClient(app) as controls:
                                controls.post('/login', data={'password': password}, follow_redirects=False)
                                assert controls.post(f'/api/jobs/{job}/writing/cancel').status_code == 202
                            cancelled = True
                    if progress.get('verification_ms') is not None:
                        metrics.append(progress)
                time.sleep(.05)
            assert future.done(), 'Live writing exceeded acceptance deadline'
            future.result()
        state = writing.status(job)
        if cancel_resume:
            assert cancelled and state['status'] == 'cancelled' and state['completed'] == 0
            assert writer('/browser/status', {})['busy'] is False
            restored = subprocess.run(['node', str(ROOT / 'scripts/durable_google_docs_fixture.mjs'),
                                       'restore', str(manifest_path)], capture_output=True, text=True, timeout=90)
            assert restored.returncode == 0, 'Owned fixture restoration failed'
            with TestClient(app) as controls:
                controls.post('/login', data={'password': password}, follow_redirects=False)
                assert controls.post(f'/api/jobs/{job}/writing/resume').status_code == 202
            assert runner.run_once()
            state = writing.status(job)
        if state['status'] != 'completed':
            raise RuntimeError('Live writing stopped safely: ' + str(state['error_code']))
        assert state['completed'] == len(texts)
        assert partial, 'No intermediate acknowledged text-entry progress observed'
        expected = manifest['source']
        for answer in texts:
            expected = expected.replace('[Answer Here]', answer.replace('\t', '        '), 1)
        assert writer('/browser/text', {'targetUrl': target})['text'] == expected
        # Independent structural assertion: TXT spaces alone cannot prove a tab.
        original = Document(app.state.store.get(job)['source_path'])
        expected_literal = '\n'.join(p.text for p in original.paragraphs)
        for answer in texts:
            expected_literal = expected_literal.replace('[Answer Here]', answer, 1)
        final_bytes, _, _ = export()
        actual_literal = '\n'.join(p.text for p in Document(BytesIO(final_bytes)).paragraphs)
        assert actual_literal == expected_literal
        with app.state.store.connect() as db:
            handles = db.execute('SELECT task_id FROM browser_write_entries WHERE job_id=? ORDER BY sequence', (job,)).fetchall()
        metrics = [writer('/browser/tasks/status', {'taskId': row[0]})['progress'] for row in handles]
        # Recreate API against the same SQLite state: verified progress survives.
        reopened = create_app(root, admin_password=password, writer_request=writer)
        assert reopened.state.writing.status(job)['completed'] == len(texts)
        return {'status': 'passed', 'answers_verified': len(texts), 'incremental_samples': len(partial),
                'cancellation_and_restored_resume_tested': cancel_resume,
                'elapsed_seconds': round(time.monotonic() - started, 3), 'dashboard_closed_during_write': True,
                'api_reopen_progress_preserved': True, 'real_model_tested': False, 'stage_metrics': metrics[-2:]}


if __name__ == '__main__':
    print(json.dumps(run(Path(sys.argv[1]))))
